#!/usr/bin/env bash
source env.sh
exec > sessions.log 2>&1
trap 'echo $? > run.status' EXIT
sha256sum --quiet -c sources.sha256 data.sha256
{
    date -Is
    uname -srmo
    grep PRETTY_NAME /etc/os-release
    grep -m1 'model name' /proc/cpuinfo
    nproc --all
    uptime
    free -h
    cat /proc/sys/kernel/perf_event_paranoid
    "${cmd[@]}" -c 'import importlib.metadata as m,sys,numpy,openfhe,os; assert sys.prefix!=sys.base_prefix; print(sys.version,m.version("openfhe"),numpy.__version__,os.sched_getaffinity(0),os.getenv("OMP_NUM_THREADS"),os.getenv("OPENBLAS_NUM_THREADS"))'
    mpstat -P "$cpus" 1 1
} > environment.log
"${cmd[@]}" batch.py
{
    date -Is
    uptime
    mpstat -P "$cpus" 1 1
} > end.log
sha256sum results/*.json field.json turbine.json environment.log end.log > outputs.sha256
