"""Keep OpenCV's main-thread preview responsive during Pi terminal prompts."""

import codecs
import os
import select
import sys
import time

import cv2

from sensor_runtime import WINDOW, render_observation


class TerminalCommands:
    """Nonblocking, line-buffered terminal input for continuous main-thread capture."""
    def __init__(self, stream=None):
        self.stream = sys.stdin if stream is None else stream
        self.fd = self.stream.fileno()
        self.buffer = ''
        self.decoder = codecs.getincrementaldecoder(self.stream.encoding or 'utf-8')()

    def poll(self):
        if '\n' not in self.buffer:
            readable, _, _ = select.select([self.fd], [], [], 0)
            if not readable:
                return None
            chunk = os.read(self.fd, 4096)
            if not chunk:
                if self.buffer:
                    result, self.buffer = self.buffer, ''
                    return result.rstrip('\r')
                raise EOFError('Terminal input closed.')
            self.buffer += self.decoder.decode(chunk)
        if '\n' in self.buffer:
            result, self.buffer = self.buffer.split('\n', 1)
            return result.rstrip('\r')
        return None

    def ask(self, prompt):
        print(prompt, end='', flush=True)
        while True:
            answer = self.poll()
            if answer is not None:
                return answer
            select.select([self.fd], [], [], .05)


class CalibrationPreview:
    keeps_preview_open = True

    def __init__(self, session, baseline=None, ui=cv2, input_stream=None, clock=time.monotonic):
        self.session = session
        self.baseline = baseline
        self.ui = ui
        self.stream = sys.stdin if input_stream is None else input_stream
        self.clock = clock
        self.buffer = ''
        self.decoder = codecs.getincrementaldecoder(self.stream.encoding or 'utf-8')()
        self.next_display = 0

    def _show(self, prompt, force=False):
        now = self.clock()
        if force or now >= self.next_display:
            row, frame, result = self.session.read(self.baseline)
            image = render_observation(frame, result, self.session.setup, row,
                                       'Terminal input: ' + prompt.strip())
            self.ui.imshow(WINDOW, image)
            self.next_display = now + 0.1
        key = self.ui.waitKey(10) & 0xFF
        if key == ord('q') or self.ui.getWindowProperty(WINDOW, cv2.WND_PROP_VISIBLE) == 0:
            raise KeyboardInterrupt

    def __call__(self, prompt):
        """Like input(), but poll stdin while updating video; no camera/GUI worker thread."""
        try:
            fd = self.stream.fileno()
        except (AttributeError, OSError, ValueError) as error:
            raise ValueError('Use a real Pi desktop terminal for the live calibration prompts.') from error
        print(prompt, end='', flush=True)
        previous_report = self.session.report_performance
        self.session.report_performance = False  # Avoid interrupting the typed terminal line.
        try:
            self._show(prompt, force=True)
            while True:
                if '\n' in self.buffer:
                    line, self.buffer = self.buffer.split('\n', 1)
                    return line.rstrip('\r')
                readable, _, _ = select.select([fd], [], [], 0)
                if readable:
                    chunk = os.read(fd, 4096)
                    if not chunk:
                        if self.buffer:
                            line, self.buffer = self.buffer, ''
                            return line.rstrip('\r')
                        raise EOFError('Terminal input closed.')
                    self.buffer += self.decoder.decode(chunk)
                self._show(prompt)
        finally:
            self.session.report_performance = previous_report


def recording_preview(view, stats, fps, processing_ms, skipped):
    """Append recording feedback without covering the detector or its overlays."""
    from colour_test import bar
    import numpy as np
    width = view.shape[1]
    details = stats.text() if stats is not None else 'Recording continuously | zero | cal NAME | val NAME | status | help | stop'
    perf = f'{fps:.1f} processed FPS | Processing {processing_ms:.2f} ms | Skipped in run {skipped}'
    return np.vstack((view, bar(width, details), bar(width, perf)))
