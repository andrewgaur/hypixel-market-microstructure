import hashlib
import argparse
import math
import pandas as pd
import numpy as np

from pathlib import Path
from kalshi_data_collector import REQUIRED_COLUMNS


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



def ofi(
    bid: float,
    ask: float,
    bid_volume: float,
    ask_volume: float,
    previous_bid: float,
    previous_ask: float,
    previous_bid_volume: float,
    previous_ask_volume: float
) -> float:

    # additional ofi function for checking and updating segments

    if bid > previous_bid:
        bid_event = bid_volume
    elif bid < previous_bid:
        bid_event = -previous_bid_volume
    else:
        bid_event = bid_volume - previous_bid_volume

    if ask < previous_ask:
        ask_event = ask_volume
    elif ask > previous_ask:
        ask_event = -previous_ask_volume
    else:
        ask_event = ask_volume - previous_ask_volume


    return bid_event - ask_event



def clean_segment_and_ofi(
    raw: pd.DataFrame, 
    gap_seconds: float
) -> tuple[pd.DataFrame, pd.DataFrame, dict]:
    
    """
    clean observation set and prevent missing/wrong data from entering analysis script
    check timestamps and quotes, save reasons for invalid rows, sort items
    
    separate into segments, broken by invalid rows or gaps > gap_seconds.
    """
    
    
    missing = [col for col in REQUIRED_COLUMNS if col not in raw.columns]    
    
    if missing:
        raise ValueError(f"missing column {','.join(missing)}")
    
    
    # copy to be edited without messing with the raw response
    data = raw.copy()
    
    data["Source_Row"] = np.arange(2, len(data) + 2)
    data["Timestamp"] = pd.to_datetime(data["Timestamp"], utc=True, errors="coerce")
    data["Ticker"] = data["Ticker"].astype("string").str.strip()

    for column in REQUIRED_COLUMNS[2:]:
        data[column] = pd.to_numeric(data[column], errors="coerce")

    data = data.sort_values(["Ticker", "Timestamp", "Source_Row"],
        na_position="last").reset_index(drop=True)

    duplicate = data.duplicated(["Ticker", "Timestamp"],
        keep = False) & data["Timestamp"].notna()
    
    numeric = data[list(REQUIRED_COLUMNS[2:])].to_numpy(float)
    finite = np.isfinite(numeric).all(axis=1)
    
    
    # reasons, expected type of a list of lists of strings (the reasons for invalid data)
    reasons: list[list[str]] = [[] for _ in enumerate(data)] # enum vs range(len(x))
    
    # helper `mark`
    # attach problem label to certain rows
    # t/f mask into row position and append the reason
    
    def mark(mask: np.ndarray | pd.Series, reason:str) -> None:
        
        """
        basically
        when mark is called (later), the values that are passed through mark
        are masks [series' of bool T/F] with the True values are the indices with issues
        like isna() or eq("") (missing value). So using `mask` we can figure out which values
        have issues by using the indices of the True values in the ndarray `mask`.
        
        now, np.flatnonzero returns an array of those indices that are nonzero (not False, so True) which
        are the indices with issues (np.asarray(mask) is passed through np.flatnonzero, which just
        makes the mask into an array, which is required for np.flatnonzero)
        
        so then, for every item `index` in that array of indices, the reason for the issue at that index
        is appended to that index in the list `reasons`
        
        so after all possible issues are ran through `mark`, reasons will be a list of lists, with
        any reason for an error in the dataset stored at `reasons`' corresponding index
        """
        
        
        for index in np.flatnonzero(np.asarray(mask)):
            reasons[index].append(reason)
    
    
    # the uses of `mark` mentioned previously
    # all the rows that would have issues, with the reason for that issue
    # ie, an na value in timestamp has the error reason 'invalid timestamp'
            
    mark(data["Timestamp"].isna(), "invalid timestamp")
    mark(data["Ticker"].isna() | data["Ticker"].eq(""), "missing item")
    mark(~finite, "missing or non-finite number")
    mark(duplicate, "duplicate item and timestamp")
    mark(finite & ((data["Top_Bid"] <= 0) | (data["Top_Ask"] <= 0)), "non-positive price")
    mark(finite & ((data["Bid_Volume"] < 0) | (data["Ask_Volume"] < 0)), "negative volume")
    mark(finite & (data["Top_Bid"] > data["Top_Ask"]), "bid above ask")
    

    # then mark the corresponding rows in data
    data["Rejection_Reasons"] = ["; ".join(row_reasons) for row_reasons in reasons]
    
    # if there is no reason at the corresponding index in `reasons`, then
    # that row's Rejection_Reason is empty, so that row can be saved as valid
    # which is done using a mask to mark rows with empty rejection_reason values as True

    data["Valid"] = data["Rejection_Reasons"].eq("")
    
    # and then mark each segment
    # which is used to make sure data isn't analyzed across invalid rows or gaps
    
    data["Segment"] = pd.Series(pd.NA, index=data.index, dtype="Int64")
    
    
    
    """   !!! Review this !!!   """
    for _, positions in data.groupby("Ticker", sort=False, dropna=False).indices.items():
        segment = 0
        previous_time = None
        previous_was_valid = False

        for position in positions:
            current_time = data.at[position, "Timestamp"]
            current_is_valid = bool(data.at[position, "Valid"])


            if not current_is_valid:
                previous_was_valid = False
                previous_time = current_time if pd.notna(current_time) else None

                continue

            elapsed = None if previous_time is None else (
                current_time - previous_time).total_seconds()
            if not previous_was_valid or elapsed is None or not (
                0 < elapsed <= gap_seconds):
                segment += 1

            data.at[position, "Segment"] = segment
            previous_time = current_time
            previous_was_valid = True
            

    # dealing with valid and rejected rows
    
    rejected = data.loc[~data["Valid"], ["Source_Row", *REQUIRED_COLUMNS, "Rejection_Reasons"]].copy()
    valid = data.loc[data["Valid"]].copy()
    
    # only save analysis parts to valid rows to be used later (NOT all the rows)
    
    valid["Segment"] = valid["Segment"].astype(int)
    valid["Mid_Price"] = (valid["Top_Bid"] + valid["Top_Ask"]) / 2
    valid["OFI"] = np.nan
    
    for _, positions in valid.groupby(["Ticker", "Segment"], sort=False).indices.items():
        
        group = valid.loc[positions].sort_values("Timestamp")
        prev = None
        
        for pos, row in group.iterrows():
            if prev is not None:
                valid.at[pos, "OFI"] = ofi(
                    row["Top_Bid"],
                    row["Top_Ask"],
                    row["Bid_Volume"],
                    row["Ask_Volume"],
                    prev["Top_Bid"],
                    prev["Top_Ask"],
                    prev["Bid_Volume"],
                    prev["Ask_Volume"],
                )
            prev = row
            
    reason_cts: dict[str, int] = {}
    for row_reason in reasons:
        for reason in row_reason:
            reason_cts[reason] = reason_cts.get(reason, 0) + 1
            
    summary = {
        "input_rows": len(data),
        "valid_rows": len(valid),
        "rejected_rows": len(rejected),
        "items": valid["Ticker"].nunique(),
        "segments": valid.groupby(["Ticker", "Segment"]).ngroups,
        "rejection_reason_counts": reason_cts
    }

    return valid.reset_index(drop = True), rejected, summary




def save_plot(predictions: pd.DataFrame, output: Path) -> None:

    """
    make the test results easier to visually inspect

    if matplotlib is installed, draw actual vs predicted returns for each item.
    the diagonal reference line represents perfect predictions
    """

    if predictions.empty:
        return
    try:
        import matplotlib

        matplotlib.use("Agg")
        import matplotlib.pyplot as plt

    except ImportError:
        (output / "plot_not_created.txt").write_text("install matplotlib to create" \
        "the optional chart.\n", encoding="utf-8")
        return

    items = sorted(predictions["Ticker"].unique())
    columns = 2
    rows = math.ceil(len(items) / columns)

    figure, axes = plt.subplots(rows,
        columns,
        figsize = (10, 4 * rows),
        squeeze = False )

    for axis, item in zip(axes.flat, items, strict=True):
        group = predictions[predictions["Ticker"] == item]
        actual = group["Future_Return_Bps"]
        predicted = group["Predicted_OFI_Return_Bps"]

        axis.scatter(actual, predicted, s=8, alpha=0.45)

        low = min(actual.min(), predicted.min())
        high = max(actual.max(), predicted.max())

        axis.plot([low, high], [low, high], "--", color="black", linewidth=1)

        axis.set_title(item)
        axis.set_xlabel("Actual future return (bp)")
        axis.set_ylabel("Predicted future return (bp)")

    for axis in axes.flat[len(items) :]:
        axis.set_visible(False)

    figure.suptitle("Held-out predictions versus outcomes")
    figure.tight_layout()

    figure.savefig(output / "predictions_vs_actual.png", dpi=150)

    plt.close(figure)