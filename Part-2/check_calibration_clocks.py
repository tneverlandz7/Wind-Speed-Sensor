"""Run on the reference laptop before AND after capture: python check_calibration_clocks.py."""
from datetime import datetime, timezone
import json
from pathlib import Path
import queue
import re
import shlex
import socket
import subprocess
import threading

from calibration_timing import MAX_UNCERTAINTY_S, measure_clock_offset

REMOTE_PROBE = '''import json, socket, sys, time
from pathlib import Path
identity = dict(boot_id=Path('/proc/sys/kernel/random/boot_id').read_text().strip(), hostname=socket.gethostname())
for request in sys.stdin:
    print(json.dumps(dict(epoch_s=time.time(), **identity)), flush=True)
'''


class SshClockProbe:
    def __init__(self, destination, timeout=30):
        if not re.fullmatch(r'(?:[A-Za-z0-9_][A-Za-z0-9_.-]*@)?[A-Za-z0-9_\[][A-Za-z0-9_.:\[\]-]*', destination):
            raise ValueError('Use an SSH destination such as pi@raspberrypi.local, without options or commands.')
        self.destination = destination
        self.timeout = timeout
        self.process = None
        self.responses = queue.Queue()

    def __enter__(self):
        # Only constant Python code enters the remote shell; destination is an argv item.
        command = ['ssh', '-T', '-o', 'ConnectTimeout=10', '-o', 'ServerAliveInterval=5',
                   '-o', 'ServerAliveCountMax=2', '--', self.destination,
                   'python3 -u -c ' + shlex.quote(REMOTE_PROBE)]
        self.process = subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        text=True, bufsize=1)
        def read_responses():
            try:
                for line in self.process.stdout:
                    self.responses.put(line)
            finally:
                self.responses.put(None)
        self.reader = threading.Thread(target=read_responses, daemon=True)
        self.reader.start()
        return self

    def __call__(self):
        try:
            self.process.stdin.write('time\n')
            self.process.stdin.flush()
            response = self.responses.get(timeout=self.timeout)
        except (BrokenPipeError, queue.Empty) as error:
            raise OSError('SSH clock probe failed or timed out; check network and Pi login.') from error
        if response is None:
            raise OSError('SSH clock probe ended without a timestamp; check the login error above.')
        try:
            return json.loads(response)
        except json.JSONDecodeError as error:
            raise ValueError('Unexpected SSH output; the Pi must provide Python 3 and clean timestamp responses.') from error

    def __exit__(self, *args):
        if self.process.stdin:
            try:
                self.process.stdin.close()
            except BrokenPipeError:
                pass
        try:
            self.process.wait(timeout=2)
        except subprocess.TimeoutExpired:
            self.process.terminate()
            try:
                self.process.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
        self.reader.join(timeout=1)
        self.process.stdout.close()


def main():
    print('Run on the SAME reference laptop before and after the Pi recording. This does not set clocks.')
    destination = input('Pi SSH destination (e.g. pi@raspberrypi.local): ').strip()
    stamp = datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%S_%f')
    output = Path(input('Save clock check JSON [clock_check_' + stamp + '.json]: ').strip()
                  or 'clock_check_' + stamp + '.json').expanduser()
    if output.exists():
        raise ValueError('Clock-check output already exists; choose a new filename.')
    with SshClockProbe(destination) as exchange:
        exchange()  # Establish SSH/authentication before measuring round trips.
        result = measure_clock_offset(exchange)
    result.update(laptop_hostname=socket.gethostname(), ssh_destination=destination)
    with output.open('x', encoding='utf-8') as handle:
        json.dump(result, handle, indent=2, allow_nan=False)
        handle.write('\n')
    print(f"Saved {output.resolve()}; Pi minus laptop = {result['pi_minus_laptop_s']:+.6f} s, "
          f"uncertainty <= {result['uncertainty_s']:.6f} s.")
    if result['uncertainty_s'] > MAX_UNCERTAINTY_S:
        print('Too uncertain for calibration. Improve the connection and repeat this check.')


if __name__ == '__main__':
    try:
        main()
    except (OSError, ValueError, EOFError, KeyboardInterrupt) as error:
        print(f'Clock check stopped: {error}')
