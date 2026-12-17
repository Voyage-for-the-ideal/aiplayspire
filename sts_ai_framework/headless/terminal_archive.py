"""Publish the game's original .run only after validating a formal terminal."""
from __future__ import annotations

from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import re
import stat
import tempfile


LAUNCHER_PROJECT_ENV = 'AIP_FORMAL_COLLECTION_PROJECT'
ATTEMPT_ENV = 'AIP_FORMAL_ATTEMPT_DIR'


def sha256(path):
    with path.open('rb') as stream:
        return hashlib.file_digest(stream, 'sha256').hexdigest()


def file_identity(path):
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(f'Expected a regular file: {path}')
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def synced_directory(path):
    if hasattr(os, 'O_DIRECTORY'):
        fd = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
        try:
            os.fsync(fd)
        finally:
            os.close(fd)


def publish_index(path, record):
    """First writer wins. An interrupted publication can retry the same index."""
    fd, name = tempfile.mkstemp(dir=path.parent)
    temp = Path(name)
    try:
        with os.fdopen(fd, 'w', encoding='utf-8') as stream:
            json.dump(record, stream, ensure_ascii=False, sort_keys=True)
            stream.write('\n')
            stream.flush()
            os.fsync(stream.fileno())
        try:
            os.link(temp, path)
        except FileExistsError:
            file_identity(path)
            existing = json.loads(path.read_text(encoding='utf-8'))
            identity = ('schema', 'episode_id', 'sha256', 'trace_sha256', 'final_chain', 'outcome')
            if not isinstance(existing, dict) or any(existing.get(k) != record[k] for k in identity):
                raise ValueError(f'Terminal archive index conflict: {path.name}')
    finally:
        temp.unlink(missing_ok=True)
    synced_directory(path.parent)


class TerminalArchive:
    def __init__(self, project, runtime, batch):
        if not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,79}', batch):
            raise ValueError('Invalid formal collection batch ID')
        self.project = Path(project).resolve(strict=True)
        self.runtime = Path(runtime).resolve(strict=True)
        self.batch = batch
        self.directory = self.project / 'terminal-episodes'
        self.index = self.project / 'terminal-episode-index'
        self.check_current()

    def check_current(self):
        entry = self.project / 'current-collector'
        if (self.runtime.parent != self.project or not entry.is_symlink()
                or entry.resolve(strict=True) != self.runtime):
            raise ValueError('Formal collection requires the current-collector runtime')

    @contextmanager
    def attempt(self):
        self.check_current()
        previous = os.environ.get(ATTEMPT_ENV)
        with tempfile.TemporaryDirectory(dir=self.runtime, prefix='.formal-attempt-') as directory:
            os.environ[ATTEMPT_ENV] = directory
            try:
                yield Path(directory)
            finally:
                if previous is None:
                    os.environ.pop(ATTEMPT_ENV, None)
                else:
                    os.environ[ATTEMPT_ENV] = previous

    def verified_source(self, result, staging):
        """Accept only a fresh result from the collector's full episode validator."""
        self.check_current()
        episode = result.get('episode_id') or ''
        receipt = result.get('terminal') or {}
        validation = result.get('validation') or {}
        chain = result.get('final_chain') or ''
        if (not re.fullmatch(r'[0-9a-f]{32}', episode) or result.get('status') != 'complete'
                or result.get('censored') is not False or receipt.get('run_id') != episode
                or receipt.get('outcome') not in ('victory', 'defeat')
                or validation.get('valid') is not True or validation.get('status') != 'complete'
                or not re.fullmatch(r'[0-9a-f]{64}', chain) or validation.get('final_chain') != chain):
            raise ValueError('Formal archive requires a validated terminal episode')

        if (staging.parent != self.runtime or not staging.name.startswith('.formal-attempt-')
                or staging.resolve(strict=True) != staging):
            raise ValueError('Invalid formal attempt directory')
        trace = staging / 'episodes' / f'{episode}.jsonl.gz'
        if Path(result['path']).absolute() != trace or trace.parent.resolve(strict=True) != trace.parent:
            raise ValueError('Formal archive requires the canonical collector episode path')
        before = file_identity(trace)
        if sha256(trace) != result.get('sha256') or file_identity(trace) != before:
            raise ValueError('Sealed episode bytes changed after validation')

        sources = list((staging / 'save').glob('runs/*/*.run'))
        if len(sources) != 1:
            raise ValueError(f'Expected one native .run for the formal attempt, found {len(sources)}')
        source = sources[0]
        if source.resolve(strict=True) != source or source.parent.name != receipt.get('character'):
            raise ValueError('Native .run path does not match the attempt')
        before = file_identity(source)
        native = json.loads(source.read_text(encoding='utf-8'))
        if (not isinstance(native, dict) or not isinstance(native.get('play_id'), str) or not native['play_id']
                or str(native.get('seed_played')) != str(result.get('seed'))
                or native.get('character_chosen') != receipt.get('character')
                or type(native.get('ascension_level')) is not int or native['ascension_level'] != receipt.get('ascension')
                or type(native.get('floor_reached')) is not int or native['floor_reached'] != receipt.get('native_floor')
                or native.get('victory') is not (receipt['outcome'] == 'victory')):
            raise ValueError('Native .run does not match the validated terminal')
        digest = sha256(source)
        if file_identity(source) != before:
            raise ValueError('Native .run changed during validation')
        return source, digest, before[0]

    @staticmethod
    def require_directory(directory, device):
        directory.mkdir(exist_ok=True)
        if directory.is_symlink() or not directory.is_dir() or directory.stat().st_dev != device:
            raise ValueError(f'Archive directory must be local and on the attempt filesystem: {directory}')

    @staticmethod
    def install_run(source, dest, digest):
        try:
            os.link(source, dest, follow_symlinks=False)
        except FileExistsError:
            file_identity(dest)
            if sha256(dest) != digest:
                raise ValueError(f'Terminal archive file conflict: {dest.name}')
        synced_directory(dest.parent)

    def publish(self, result, staging):
        source, digest, device = self.verified_source(result, staging)
        episode, receipt = result['episode_id'], result['terminal']
        for directory in (self.directory, self.index):
            self.require_directory(directory, device)

        dest = self.directory / f'{episode}.run'
        index = self.index / f'{episode}.json'
        if dest.exists() or dest.is_symlink():
            file_identity(dest)
            if sha256(dest) != digest:
                raise ValueError(f'Terminal archive file conflict: {dest.name}')
        record = {'schema': 'formal-terminal-run-v1', 'episode_id': episode,
                  'formal_batch_id': self.batch, 'outcome': receipt['outcome'],
                  'role': receipt.get('character'), 'ascension': receipt.get('ascension'),
                  'source_name': source.name, 'archive_path': str(dest), 'sha256': digest,
                  'trace_sha256': result['sha256'], 'final_chain': result['final_chain'], 'training_admission': False}
        publish_index(index, record)
        self.install_run(source, dest, digest)
        return {'status': 'published', 'path': str(dest), 'index': str(index)}

    def preserve_run(self, result, staging):
        """Keep a verified native run separate from the corpus when publication fails."""
        source, digest, device = self.verified_source(result, staging)
        directory = self.project / 'terminal-episode-recovery'
        self.require_directory(directory, device)
        dest = directory / f'{result["episode_id"]}-{digest}.run'
        self.install_run(source, dest, digest)
        return str(dest)
