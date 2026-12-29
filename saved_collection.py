"""Read package-bound saved collection observations; no update capability."""
import hashlib
import json
import re
from pathlib import Path
from performance_reader import safe_path

class SavedCollection:
    def __init__(self, root):
        self.root = Path(root)

    def status(self):
        try:
            value = json.loads(safe_path(self.root, 'updates/current.json').read_bytes())
            if not isinstance(value, dict):
                return {}
            return value
        except (OSError, ValueError):
            return {}

    def download(self, attempt):
        if not re.fullmatch('[0-9a-f]{32}', attempt):
            raise ValueError('Invalid saved observation identity')
        state = json.loads(safe_path(self.root, 'updates/'+attempt+'/attempt.json').read_bytes())
        if not isinstance(state, dict) or state.get('attempt_id') != attempt:
            raise ValueError('Saved observation attempt differs')
        raw = safe_path(self.root, 'updates/'+attempt+'/collection.json').read_bytes()
        if hashlib.sha256(raw).hexdigest() != state.get('collection_sha256'):
            raise ValueError('Saved collection observation is damaged')
        return raw

    def observation(self, state, package_id):
        packages = [state.get(key) for key in ('package', 'postseason_package')]
        if not package_id or not any(isinstance(item, dict) and item.get('package_id') == package_id
                                     for item in packages):
            return None
        if not state.get('collection_sha256'):
            return None
        raw = self.download(state['attempt_id'])
        if hashlib.sha256(raw).hexdigest() != state['collection_sha256']:
            raise ValueError('Saved observation selection changed')
        value = json.loads(raw)
        if not isinstance(value, dict) or not {'observed_at', 'availability'} <= value.keys():
            raise ValueError('Invalid saved collection observation')
        return value
