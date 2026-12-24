set -euo pipefail
umask 077
ulimit -c 0
export HOME="$PWD" TMPDIR="$PWD/tmp" XDG_CACHE_HOME="$PWD/cache" SCREENDIR="$PWD/screen"
export PYTHONDONTWRITEBYTECODE=1 PYTHONNOUSERSITE=1 PYTHONHASHSEED=0
export OMP_NUM_THREADS=4 OMP_THREAD_LIMIT=4 OMP_DYNAMIC=FALSE OPENBLAS_NUM_THREADS=1 MKL_NUM_THREADS=1 NUMEXPR_NUM_THREADS=1
unset PYTHONPATH PYTHONOPTIMIZE
mkdir -p tmp cache screen results
python="${PYTHON:-$PWD/../.venv/bin/python}"
cpus="${ROTKEY_CPUS:-2,4,6,8}"
cmd=(taskset -c "$cpus" "$python" -B)
