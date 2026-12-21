"""Record window commands without blocking the camera preview."""

import codecs
import os
import select
import sys

import numpy as np

from .colour_controls import bar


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


def recording_preview(view, stats, fps, processing_ms, skipped):
    """Append recording feedback without covering the detector or its overlays."""

    width = view.shape[1]
    details = (
        stats.text()
        if stats is not None
        else 'Recording continuously | zero | cal NAME | val NAME | status | help | stop'
    )
    perf = f'{fps:.1f} processed FPS | Processing {processing_ms:.2f} ms | Skipped in run {skipped}'
    return np.vstack((view, bar(width, details), bar(width, perf)))
