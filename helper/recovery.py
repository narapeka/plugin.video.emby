"""Event-driven catch-up for one server connection. No periodic sync."""
import threading
from time import monotonic


class SyncRecovery:
    RETRY_SECONDS = (30, 60, 120, 300, 900)

    def __init__(self):
        self.lock = threading.Lock()
        self.socket_ready = threading.Event()
        self.stopped = False
        self.running = True  # The server schedules the initial scan.
        self.pending = False
        self.failures = 0
        self.retry_at = 0
        self.need_views = False
        self.deletions_only = False

    def stop(self):
        with self.lock:
            self.stopped = True
            self.pending = False
            self.socket_ready.set()

    def connected(self):
        with self.lock:
            if self.stopped:
                return
            self.socket_ready.set()
            self.pending = True
            self.deletions_only = False

    def request(self):
        with self.lock:
            self.pending = not self.stopped
            self.deletions_only = False

    def retry_deletions(self):
        with self.lock:
            # A connection gap during this scan still needs content discovery.
            if not self.pending:
                self.deletions_only = True

    def defer(self):
        with self.lock:
            self.pending = not self.stopped
            self.running = False

    def claim(self):
        with self.lock:
            if self.stopped or self.running or not self.pending or monotonic() < self.retry_at:
                return False
            self.running = True
            return True

    def begin(self):
        # Consume events only once the library lock is held. A later disconnect
        # and reconnect may leave a gap beyond this scan's checkpoint.
        with self.lock:
            self.pending = False
            return not self.stopped

    def finish(self, success):
        with self.lock:
            self.running = False
            if success:
                self.failures = 0
                self.retry_at = 0
                return 0
            self.pending = True
            delay = self.RETRY_SECONDS[min(self.failures, len(self.RETRY_SECONDS) - 1)]
            self.failures += 1
            self.retry_at = monotonic() + delay
            return delay
