#!/usr/bin/env sh
set -eu

# 从脚本目录向上定位已初始化的仓库，不依赖调用方 cwd。
script_dir=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd -P)
repo_root=
probe=$script_dir
while :; do
  if [ -d "$probe/.project-memory/tooling/project_memory" ]; then
    repo_root=$probe
    break
  fi
  parent=$(dirname -- "$probe")
  [ "$parent" != "$probe" ] || break
  probe=$parent
done

if [ -z "$repo_root" ]; then
  echo '找不到已初始化的仓库：请确认脚本位于含 .project-memory/tooling/project_memory 的仓库内，并先运行 project-memory init' >&2
  exit 1
fi

python_cmd=${PROJECT_MEMORY_PYTHON:-${PYTHON:-python3}}
python_path=$(command -v -- "$python_cmd" 2>/dev/null || true)
if [ -z "$python_path" ] || [ ! -x "$python_path" ]; then
  echo "找不到可执行的 Python 解释器：$python_cmd；请设置 PROJECT_MEMORY_PYTHON 或 PYTHON 为可用路径" >&2
  exit 127
fi
case $python_path in
  /*|[A-Za-z]:[\\/]*) ;;
  *) python_path=$(CDPATH= cd -- "$(dirname -- "$python_path")" && pwd -P)/$(basename -- "$python_path") ;;
esac

exec "$python_path" -I -P -c \
  'import sys;sys.path.insert(0,sys.argv[1]);from project_memory.cli import main;raise SystemExit(main(sys.argv[2:]))' \
  "$repo_root/.project-memory/tooling" "$@"
