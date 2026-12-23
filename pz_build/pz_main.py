"""Start file of the installed Pressure Zero program (built by pz_build/build.py)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from manuals.desktop import main
    sys.exit(main())
