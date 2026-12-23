"""Waiting for a state in Qt tests (holds no tests itself).

A fixed QTest.qWait is short somewhere: focus changes, queued calls, timers and animations take several event
rounds, and a throttled machine may spend the whole pause without running a second one.
"""
import time

from PySide6.QtTest import QTest


def until(check, seconds=15):
    """Run Qt events until check() holds, then return what it says."""
    deadline = time.monotonic() + seconds
    while not check() and time.monotonic() < deadline:
        QTest.qWait(10)
    return check()


def settled(read, seconds=15):
    """Run Qt events until read() gives the same value three rounds in a row (layouts move over several)."""
    seen = []

    def same():
        seen.append(read())
        return len(seen) > 2 and seen[-1] == seen[-2] == seen[-3]

    until(same, seconds)
    return seen[-1]
