"""Request local copies of selected NFL inputs. Never import or open placeholders."""
import subprocess
import sys
import threading
import time

# Use Foundation from the system JavaScript bridge without requiring Xcode or
# PyObjC on the host. The path is argv data, never interpolated into a script.
_REQUEST = """
ObjC.import('Foundation');
function run(args) {
    const url = $.NSURL.fileURLWithPath(args[0]);
    return $.NSFileManager.defaultManager.startDownloadingUbiquitousItemAtURLError(url, null);
}
"""


def request_download(path, modified_ns):
    if sys.platform != 'darwin':
        return 'iCloud retrieval requires a Mac.'
    if path.is_symlink() or not path.is_file() or path.stat().st_mtime_ns != modified_ns:
        return 'File changed before download. Check for new files.'
    result = subprocess.run(
        ['/usr/bin/osascript', '-l', 'JavaScript', '-e', _REQUEST, str(path)],
        capture_output=True, text=True, timeout=8, check=False)
    if result.returncode or result.stdout.strip() != 'true':
        return 'macOS could not start the download. Check iCloud access on the host Mac.'
    return None


class Downloads:
    """Track at most the current selections. Only a new catalog can establish readiness."""
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}

    def _request(self, path, modified_ns, attempt):
        try:
            error = request_download(path, modified_ns)
        except subprocess.TimeoutExpired:
            error = 'The Mac timed out requesting this download.'
        except (OSError, subprocess.SubprocessError, UnicodeError):
            error = 'The Mac could not request this file. Check file access.'
        with self.lock:
            attempt['error'] = error

    def prepare(self, inbox, inputs, retry=False):
        now = time.monotonic()
        current = {}
        with self.lock:
            for item in inputs.values():
                if item['state'] != 'not_downloaded':
                    continue
                key = (item['id'], item['modified_ns'])
                # An unidentified CSV can be the leading candidate for both exports.
                attempt = current.get(key) or self.pending.get(key)
                if attempt and not attempt['error'] and now >= attempt['deadline']:
                    attempt['error'] = 'Still unavailable after 60 seconds. Check iCloud sync and retry.'
                if not attempt or (retry and attempt['error']):
                    attempt = dict(deadline=now + 60, error=None)
                    threading.Thread(target=self._request, daemon=True,
                                     args=(inbox / item['name'], item['modified_ns'], attempt)).start()
                current[key] = attempt
                item['state'] = 'download_failed' if attempt['error'] else 'downloading'
                item['message'] = attempt['error'] or 'Downloading from iCloud…'
            self.pending = current
