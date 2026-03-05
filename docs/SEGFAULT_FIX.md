# NumPy Segmentation Fault — Explanation and Fix

## 1. What is this error?

- **Symptom**: The process exits immediately with `Segmentation fault: 11` (or `Fatal Python error: Segmentation fault`) during a run or test.
- **Stack trace**: Usually inside a C extension such as `numpy/linalg/linalg.py` or `numpy/lib/polynomial.py` (functions like `inv`, `polyfit`, etc.).

## 2. Which part of the project is affected? Is it the frontend?

**No, it is not the frontend.** This project is a Python backend (quantitative sandbox + optional Streamlit dashboard) — there is no traditional frontend framework.

- **Where it crashes**: **Backend — the data analytics / strategy backtest dependency chain**
  `numpy` → linear algebra / polynomial operations (BLAS / LAPACK)
  Any module that imports or uses numpy can trigger this (e.g., `src.analytics`, `pandas`, `ta`, etc.).
- **Root cause**: The **NumPy in the active Python environment is linked to a broken math library backend** — on macOS this is typically the system's built-in **Accelerate** framework, whose C code crashes on certain OS/version combinations.

## 3. How to fix it completely

### Using the project virtual environment .venv (recommended)

The project ships with a `.venv` virtual environment. All dependencies are installed inside it, which avoids conflicts with the system or Conda numpy.

> **Important**: When running scripts or `pytest` inside Cursor/an IDE, if **.venv is not activated first**, the system or Anaconda Python may be used, and the segfault will still occur. Always use `source .venv/bin/activate` or invoke `.venv/bin/python` / `.venv/bin/pytest` explicitly.

**Activate before running anything:**

```bash
cd /path/to/your/project
source .venv/bin/activate   # macOS / Linux
# Then run as normal, e.g.:
python scripts/run_demo.py
python -m pytest tests/ -v
```

**Without activating**, use the full path to the venv Python:

```bash
.venv/bin/python scripts/run_demo.py
.venv/bin/python -m pytest tests/ -v
```

After activation, the terminal prompt will show `(.venv)`. Run `deactivate` to exit.

---

If you are not using `.venv`, apply one of the options below in the **same Python environment that is crashing**.

### Option A: Rebuild with Conda (recommended)

```bash
# Create a new environment with Python 3.11 (or match the project version)
conda create -n trade python=3.11 -y
conda activate trade

# Conda's numpy uses OpenBLAS, which avoids the Accelerate issue
conda install numpy pandas -y
pip install -r requirements.txt   # install the rest with pip
```

Then run the project and tests inside this environment.

### Option B: Reinstall NumPy via pip (swap BLAS backend)

```bash
# Uninstall first to avoid mixing old .so files
pip uninstall numpy -y
pip cache purge
pip install numpy --no-cache-dir --force-reinstall
```

If it still crashes, try pinning a version (1.24–1.26 is generally stable on macOS):

```bash
pip install "numpy>=1.24,<1.27" --no-cache-dir --force-reinstall
```

### Option C: Verify whether this is a local environment issue

Run the following in a **native terminal** (not in the Cursor built-in terminal or a sandboxed shell):

```bash
cd /path/to/your/project
source .venv/bin/activate   # make sure to use .venv's Python
python -c "import numpy; print('numpy OK')"
```

- If it **prints** `numpy OK`: the local `.venv` is fine. When running scripts or pytest in an IDE, always **use `.venv` explicitly** (`source .venv/bin/activate` or `.venv/bin/python`) — otherwise the system/Anaconda Python may still cause a segfault.
- If it **also segfaults**: fix the environment using Option A or B above.

## 4. Code-level mitigations already applied in this project

- **Lazy import of `ta`**: the `ta` library is only imported inside the strategy backtester when RSI is actually needed, avoiding the crash in code paths that only use `RiskEngine` without running a backtest.
  If your machine shows "numpy is fine but `ta` or another library crashes", this reduces the exposure.
- **RSI fallback implementation**: when `ta` is unavailable or raises an error, a pure pandas RSI implementation is used automatically, eliminating the `ta` dependency.

These mitigations **cannot** fix "crashes on `import numpy`" — they only reduce the dependency on `ta`. **A complete fix still requires repairing the environment** as described in Section 3.

## 5. Summary

| Item | Details |
|------|---------|
| Error type | Segmentation fault — C extension crash |
| Affected layer | **Backend**: numpy / data analytics / strategy backtest chain — **not the frontend** |
| Root cause | NumPy in the active environment is incompatible with the system BLAS / Accelerate |
| Complete fix | Rebuild with Conda or reinstall NumPy via pip in the same environment (see Section 3) |
| How to verify locally | Run `python -c "import numpy; print('ok')"` in a native terminal |
