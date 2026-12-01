"""Reuse a catalog verification while the exact files it checked are unchanged."""

from copy import deepcopy
from functools import lru_cache
import os
import stat

from . import (
    block_count_experiment, catalog, controlled_phase_experiment, data,
    ram_split_experiment, ram_split_phase_experiment, ram_split_total_experiment,
)
from .io import read_json
from .search import IndexReader


class _FileVersionUnavailable(OSError):
    pass


if os.name == "nt":
    import ctypes
    from ctypes import wintypes
    import msvcrt

    class _FileBasicInfo(ctypes.Structure):
        _fields_ = [
            ("creation_time", ctypes.c_longlong),
            ("last_access_time", ctypes.c_longlong),
            ("last_write_time", ctypes.c_longlong),
            ("change_time", ctypes.c_longlong),
            ("file_attributes", wintypes.DWORD),
        ]

    _FILE_BASIC_INFO_CLASS = 0
    _get_file_info = ctypes.WinDLL("kernel32").GetFileInformationByHandleEx
    _get_file_info.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
    _get_file_info.restype = wintypes.BOOL

    def _file_version(path):
        # Windows st_ctime is creation time. Use ChangeTime as well so an edit
        # that preserves the length and restores mtime invalidates the proof.
        with path.open("rb") as stream:
            descriptor = stream.fileno()
            state = os.fstat(descriptor)
            info = _FileBasicInfo()
            if not _get_file_info(msvcrt.get_osfhandle(descriptor), _FILE_BASIC_INFO_CLASS,
                                  ctypes.byref(info), ctypes.sizeof(info)) or info.change_time <= 0:
                raise _FileVersionUnavailable(path)
        return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, info.change_time

else:
    def _file_version(path):
        state = path.stat()
        return state.st_dev, state.st_ino, state.st_size, state.st_mtime_ns, state.st_ctime_ns


def _ordinary_files(directory):
    with os.scandir(directory) as entries:
        return {
            entry.name for entry in entries
            if entry.is_file(follow_symlinks=False)
            and not getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        }


def _verification_inputs(directory, manifest, extra_source_files=()):
    paths = [directory / "manifest.json", data.DATA / "manifest.json", data.DATA / "documents.jsonl"]
    paths.extend(catalog.ROOT / name for name in (*catalog.PRODUCER_FILES, *extra_source_files))
    paths.extend(data.ROOT / name for name in data.PREPROCESS_FILES)
    parents = {}
    for name in manifest["artifacts_sha256"]:
        artifact = directory / name
        parent = artifact.parent
        if parent not in parents:
            canonical = parent.resolve()
            regular_files = _ordinary_files(canonical) if canonical.is_relative_to(directory) else set()
            parents[parent] = canonical, regular_files
        canonical, regular_files = parents[parent]
        path = canonical / artifact.name
        # Paths other than ordinary files may resolve to a different location.
        if artifact.name not in regular_files:
            path = path.resolve()
        if not path.is_relative_to(directory):
            raise ValueError(f"索引成品指紋不符：{name}")
        paths.append(path)
    return tuple((path, _file_version(path)) for path in dict.fromkeys(paths))


@lru_cache(maxsize=32)
def _verified_manifest(loader, run_id, run_directory, versions, extra_source_files):
    run = loader(run_id)
    if _verification_inputs(run_directory, run, extra_source_files) != versions:
        raise ValueError("驗證期間實驗檔案有變動，請重新整理。")
    return run


def _load_verified_run(loader, directory, run_id, extra_source_files=()):
    directory = directory.resolve()
    try:
        manifest = read_json(directory / "manifest.json")
        versions = _verification_inputs(directory, manifest, extra_source_files)
        return deepcopy(_verified_manifest(loader, run_id, directory, versions, extra_source_files))
    except _FileVersionUnavailable:
        # If the filesystem cannot attest that a file is unchanged, use SHA256 again.
        return loader(run_id)


def load_run(run_id):
    return _load_verified_run(catalog.load_run, catalog.run_path(run_id), run_id)


def load_block_count_run(run_id):
    return _load_verified_run(block_count_experiment.load_block_count_run,
                              block_count_experiment.block_count_path(run_id), run_id,
                              block_count_experiment.EXPERIMENT_FILES)


def load_controlled_phase_run(run_id):
    directory = controlled_phase_experiment.controlled_phase_path(run_id)
    sources = controlled_phase_experiment.verification_files(read_json(directory / "manifest.json"))
    return _load_verified_run(controlled_phase_experiment.load_controlled_phase_run, directory, run_id, sources)


def load_ram_split_run(run_id):
    directory = ram_split_experiment.ram_split_path(run_id)
    scope = read_json(directory / "manifest.json").get("block_budget_scope")
    if scope == ram_split_total_experiment.BLOCK_AND_TERM_TABLE:
        return _load_verified_run(ram_split_total_experiment.load_total_ram_split_run, directory, run_id,
                                  ram_split_total_experiment.EXPERIMENT_FILES)
    return _load_verified_run(ram_split_experiment.load_ram_split_run, directory, run_id,
                              ram_split_experiment.EXPERIMENT_FILES)


def load_ram_split_phase_run(run_id):
    return _load_verified_run(ram_split_phase_experiment.load_ram_split_phase_run,
                              ram_split_phase_experiment.ram_split_phase_path(run_id),
                              run_id, ram_split_phase_experiment.EXPERIMENT_FILES)


@lru_cache(maxsize=4)
def _cached_index_reader(directory, _hashes):
    return IndexReader(directory)


def index_reader_for_artifacts(directory, fingerprints, *, prefix=""):
    """Reuse a decoded dictionary from fingerprint-verified files."""
    hashes = tuple(fingerprints.get(f"{prefix}{name}")
                   for name in ("dictionary.json", "index.jsonl", "status.json"))
    if None in hashes:
        return IndexReader(directory)
    return _cached_index_reader(directory, hashes)


def index_reader(run, method):
    directory = catalog.run_path(run["run_id"]) / method
    return index_reader_for_artifacts(directory, run["artifacts_sha256"], prefix=f"{method}/")


def clear_run_verifications():
    _verified_manifest.cache_clear()
    _cached_index_reader.cache_clear()
