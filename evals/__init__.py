"""EVAL_CODE=<folder> runs the same cases on another version of the system, such as an older commit."""
import os
import sys

if os.environ.get("EVAL_CODE"):
    sys.path.insert(0, os.environ["EVAL_CODE"])
