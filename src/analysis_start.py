import hashlib
import argparse

from pathlib import Path


def parse_arguments() -> argparse.Namespace:
    # read the user's choices from the cli
    # argparse converts text (ie --gap-seconds 90) into named python values
    # keeping the few important assumptions visible makes a run easier to
    # repeat and explain


    parser = argparse.ArgumentParser(
        description = __doc__,
        formatter_class = argparse.RawDescriptionHelpFormatter
        )

    parser.add_argument("--input", type = Path, 
        help = "collector CSV; required unless --self-test is used")
    
    parser.add_argument("--output", type=Path, default=Path("simple-ofi-run"), 
        help="new folder for this run")
    
    parser.add_argument("--overwrite", action="store_true", 
        help="replace an existing output folder")
    
    parser.add_argument("--self-test", action="store_true", 
        help="run small known-answer checks and exit")
    
    parser.add_argument("--gap-seconds", type=float, default=90, 
        help="a longer interval starts a new segment")
    
    parser.add_argument("--horizon-minutes", type=float, default=1, 
        help="how far ahead the target looks")
    
    parser.add_argument("--tolerance-seconds", type=float, default=30, 
        help="how late a future quote can be")
    
    parser.add_argument("--train-fraction", type=float, default=0.70, 
        help="earlier fraction used for training")

    
    # credit codex for this too I wouldn't have thought of these i can't lie
    return parser.parse_args()


# give the frozen input file a reproducible fingerprint
# reads the file in small chunks and update a SHA-256 digest 
# if even one byte changes, the hash almost certainly changes
# can then identify exactly which dataset produced the result

def sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024*1024), b""):
            digest.update(chunk)
    return digest.hexdigest()