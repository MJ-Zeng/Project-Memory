"""Build shim: ship the Agent Skill inside the wheel.

A wheel install has no repository root, so the ``skill/`` lookup in bootstrap
cannot reach it.  Copying the same tree into the package at build time keeps one
canonical source and makes ``init --install`` work after a plain ``pip install``.
"""
import shutil
import stat
import tarfile
import tempfile
from pathlib import Path
from zipfile import ZipFile

from setuptools import setup
from setuptools.command.bdist_wheel import bdist_wheel
from setuptools.command.build_py import build_py
from setuptools.command.sdist import sdist

ROOT = Path(__file__).resolve().parent


class build_py_with_skill(build_py):
    def run(self):
        super().run()
        source = ROOT / 'skill' / 'project-memory'
        if not source.is_dir():
            raise SystemExit(f'构建缺少 Skill 资源目录：{source}')
        target = Path(self.build_lib) / 'project_memory' / '_skill' / 'project-memory'
        shutil.copytree(source, target, dirs_exist_ok=True)


class bdist_wheel_with_launcher(bdist_wheel):
    def run(self):
        super().run()
        wheel = Path(self.distribution.dist_files[-1][2])
        with tempfile.TemporaryDirectory(dir=wheel.parent) as directory:
            replacement = Path(directory) / wheel.name
            with ZipFile(wheel) as original:
                entries = original.infolist()
                launchers = [entry for entry in entries
                             if entry.filename.endswith('.data/scripts/project-memory')]
                if len(launchers) != 1:
                    raise SystemExit('wheel 必须包含一份原生 POSIX 启动器')
                pm_helpers = [entry for entry in entries
                              if entry.filename == 'project_memory/_skill/project-memory/scripts/pm.sh']
                if len(pm_helpers) != 1:
                    raise SystemExit('wheel 必须包含一份 Skill 辅助脚本 pm.sh')
                # Use hex escapes so setuptools.build_meta cannot rewrite literal \r\n in setup.py.
                if b'\x0d\x0a' in original.read(pm_helpers[0]):
                    raise SystemExit('wheel 中的 pm.sh 必须使用 LF 行尾')
                executables = [launchers[0], pm_helpers[0]]
                if all(entry.create_system == 3 and ((entry.external_attr >> 16) & stat.S_IXUSR)
                       for entry in executables):
                    return
                # A Windows filesystem can't supply the POSIX executable bit.
                # Change ZIP metadata only, so the wheel RECORD hashes stay valid.
                for entry in executables:
                    entry.create_system = 3
                    entry.external_attr = (stat.S_IFREG | 0o755) << 16
                with ZipFile(replacement, 'w') as fixed:
                    for entry in entries:
                        fixed.writestr(entry, original.read(entry))
            replacement.replace(wheel)


class sdist_with_launcher(sdist):
    def run(self):
        super().run()
        for filename in self.archive_files:
            if not filename.endswith('.tar.gz'):
                continue
            archive = Path(filename)
            prefix = archive.name.removesuffix('.tar.gz')
            exec_names = (
                f'{prefix}/bin/project-memory',
                f'{prefix}/skill/project-memory/scripts/pm.sh',
                f'{prefix}/.agents/skills/project-memory/scripts/pm.sh',
            )
            with tempfile.TemporaryDirectory(dir=archive.parent) as directory:
                replacement = Path(directory) / archive.name
                with tarfile.open(archive, 'r:gz') as original:
                    members = original.getmembers()
                    targets = [original.getmember(name) for name in exec_names]
                    for helper in targets[1:]:
                        stream = original.extractfile(helper)
                        if stream is None or b'\x0d\x0a' in stream.read():
                            raise SystemExit(f'sdist 中的 {helper.name} 必须使用 LF 行尾')
                    if all(member.mode & stat.S_IXUSR for member in targets):
                        continue
                    for member in targets:
                        member.mode = 0o755
                    with tarfile.open(replacement, 'w:gz') as fixed:
                        for entry in members:
                            stream = original.extractfile(entry) if entry.isfile() else None
                            fixed.addfile(entry, stream)
                replacement.replace(archive)


setup(cmdclass={'build_py': build_py_with_skill, 'bdist_wheel': bdist_wheel_with_launcher,
                'sdist': sdist_with_launcher})
