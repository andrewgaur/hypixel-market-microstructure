from __future__ import annotations
# so type hints can refer to objects without having to evaluate very hint
# while the file starts

# standard library tools
import json
import math
import shutil
from pathlib import Path

# the two required analysis libraries
import numpy as np
import pandas as pd

from analysis_tools import parse_arguments, sha256, save_plot, clean_segment_and_ofi
# from kalshi_data_collector import REQUIRED_COLUMNS

# from scipy import stats # unused? forget why I needed this for something initially
# import os


#calculate OFI for single row
def calculate_ofi(
    bid: float,
    ask: float,
    bid_volume: float,
    ask_volume: float,
    previous_bid: float,
    previous_ask: float,
    previous_bid_volume: float,
    previous_ask_volume: float
) -> float:

    """
    measure the change in displayed buying vs selling pressure
    a higher bid or more size @ unchanged bid adds bid pressure, a lower bid removes it
    a lower ask or more size @ unchanged ask adds ask pressure.
    OFI equals bid-side event minus the ask-side event


    if the best bid has increased, the bid event is the new bid volume for that price (increase in pressure)
    if it decreased, the bid event is the negative of the prev bid volume for the prev price, since that volume has decreased/lost (decrease in pressure)
    if the bid price is unchanged, the bid event is the change in volume at that price (increase or decrease in pressure)
    """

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


def add_future_return(valid: pd.DataFrame, horizon_minutes: float,
    tolerance_seconds: float) -> pd.DataFrame:

    """
    define the outcome the model is trying to predict

    for every current row, find the first row in the same segment at or after
    current time plus the horizon. accept it only when it is no more than the stated
    tolerance late. return is the midpoint percentage change scaled into basis points
    10,000 * (future/current - 1)

    a row shift implies its the next observation not necessarily that it's a minute later
    """

    result = valid.copy()
    result["Target_Timestamp"] = pd.Series(pd.NaT,
         index=result.index, dtype = "datetime64[ns, UTC]")
    result["Actual_Horizon_Seconds"] = np.nan
    result["Future_Return_Bps"] = np.nan

    horizon_seconds = horizon_minutes * 60

    for _, positions in result.groupby(["Ticker", "Segment"],
        sort = False).indices.items():
        group = result.loc[positions].sort_values("Timestamp")
        group_positions = group.index.to_numpy()
        times = group["Timestamp"].to_numpy(dtype = "datetime64[ns]").astype("int64")

        midpoints = group["Mid_Price"].to_numpy(float)
        wanted = times + int(horizon_seconds * 1_000_000_000)
        future_indices = np.searchsorted(times, wanted, side = "left")

        for current_index, future_index in enumerate(future_indices):
            if future_index >= len(group):
                continue

            actual_seconds = (times[future_index] - times[current_index]) / 1_000_000_000

            if actual_seconds > horizon_seconds + tolerance_seconds:
                continue

            output_position = group_positions[current_index]
            result.at[output_position, "Target_Timestamp"] = group.iloc[future_index]["Timestamp"]
            result.at[output_position, "Actual_Horizon_Seconds"] = actual_seconds
            result.at[output_position, "Future_Return_Bps"] = 10_000 * (
                midpoints[future_index] / midpoints[current_index] - 1
            )

    return result


def fit_line(x: np.ndarray, y: np.ndarray) -> dict | None:
    """
    learn a simple relationship from training OFI and future returns
    fit "predicted return = intercept + slope * OFI" using the ordinary
    least squares formulas.

    A straight line is transparent enough to calculate & explain. Returning
    None for constant or tiny data is better than inventing an inaccurate fit
    """

    usable = np.isfinite(x) & np.isfinite(y)
    x, y = x[usable], y[usable]

    if len(x) < 2 or np.ptp(x) == 0:
        return None

    x_mean = float(x.mean())
    y_mean = float(y.mean())
    slope = float(np.sum((x - x_mean) * (y - y_mean)
    ) / np.sum((x - x_mean)** 2))

    return {"intercept": y_mean - slope * x_mean,
        "slope": slope,
        "training_rows": len(x),
        "training_mean_return": y_mean
        }


def safe_correlation(x: np.ndarray, y: np.ndarray) -> float:

    """
    summarize the linear association without a false value
    calculate pearson correlation only when both arrays vary and contain
    at least two finite pairs, otherwise return undefined
    """

    usable = np.isfinite(x) & np.isfinite(y)
    x, y = x[usable], y[usable]
    if len(x) < 2 or np.ptp(x) == 0 or np.ptp(y) == 0:
        return math.nan
    return float(np.corrcoef(x, y)[0, 1])


def train_and_test(labeled: pd.DataFrame, train_fraction: float) -> tuple[
    pd.DataFrame, pd.DataFrame, pd.Timestamp]:

    """
    use earlier data to learn, then test untouched later data

    choose one shared chronological cutoff across all items. For each item,
    train the line only on earlier features whose future target ends before
    the cutoff. freeze the line and predict later rows.

    """

    usable = labeled.dropna(subset=["OFI",
        "Future_Return_Bps",
        "Target_Timestamp"]
        ).sort_values("Timestamp")
    
    if usable.empty:
        raise ValueError("no rows have both OFI and an accepted future target")
    
    times = usable["Timestamp"].drop_duplicates().sort_values().reset_index(drop=True)
    split_index = min(len(times) - 1, max(1, int(len(times) * train_fraction)))

    cutoff = times.iloc[split_index]
    predictions: list[pd.DataFrame] = []
    summaries: list[dict] = []

    for item, group in usable.groupby("Ticker", sort=True):
        train = group[(group["Timestamp"] < cutoff) & (group["Target_Timestamp"] < cutoff)]
        test = group[group["Timestamp"] >= cutoff].copy()

        model = fit_line(train["OFI"].to_numpy(float), 
            train["Future_Return_Bps"].to_numpy(float))
        
        if model is None or len(test) < 2:
            summaries.append({"Ticker": item,
                "Status": "insufficient varying training or test data", 
                "Train_Rows": len(train),
                "Test_Rows": len(test)})
            
            continue

        test["Predicted_OFI_Return_Bps"] = model["intercept"] + model["slope"] * test["OFI"]
        test["Predicted_Zero_Return_Bps"] = 0.0
        test["Predicted_Train_Mean_Bps"] = model["training_mean_return"]
        actual = test["Future_Return_Bps"].to_numpy(float)
        ofi_prediction = test["Predicted_OFI_Return_Bps"].to_numpy(float)
        zero_prediction = test["Predicted_Zero_Return_Bps"].to_numpy(float)
        mean_prediction = test["Predicted_Train_Mean_Bps"].to_numpy(float)
        summaries.append(
            {
                "Ticker": item,
                "Train_Rows": len(train),
                "Test_Rows": len(test),
                "Train_Last_Target": train["Target_Timestamp"].max(),
                "Test_First_Feature": test["Timestamp"].min(),
                "Intercept_Bps": model["intercept"],
                "Slope_Bps_Per_OFI_Unit": model["slope"],
                "Test_Zero_Return_Rate": float(np.mean(actual == 0)),
                "Test_OFI_Return_Correlation": safe_correlation(test["OFI"].to_numpy(float), actual),
                "OFI_MAE_Bps": float(np.mean(np.abs(actual - ofi_prediction))),
                "Zero_Baseline_MAE_Bps": float(np.mean(np.abs(actual - zero_prediction))),
                "Mean_Baseline_MAE_Bps": float(np.mean(np.abs(actual - mean_prediction))),
                "OFI_MSE_Bps_Squared": float(np.mean((actual - ofi_prediction) ** 2)),
                "Zero_Baseline_MSE_Bps_Squared": float(np.mean((actual - zero_prediction) ** 2)),
                "Mean_Baseline_MSE_Bps_Squared": float(np.mean((actual - mean_prediction) ** 2)),
            }
        )

        predictions.append(test)

    combined = pd.concat(predictions, ignore_index=True) if  predictions else pd.DataFrame()

    return combined, pd.DataFrame(summaries), cutoff



def self_test() -> None:

    """
    catch mistakes with tiny known examples. checks hand-calculated OFI (+9),
    create intentional collection gap, verify neither OFI nor a future target crosses it.
    """


    if calculate_ofi(99, 101, 15, 8, 99, 101, 10, 12) != 9:
        raise ValueError("warning: OFI self-test incorrectly calculated ofi compared to hand-calculated value\ncheck calculate_ofi() function?")


    raw = pd.DataFrame(
        {
            "Timestamp": pd.to_datetime(
                ["2026-01-01T00:00:00Z", 
                "2026-01-01T00:01:00Z", 
                "2026-01-01T00:02:00Z", 
                "2026-01-01T00:10:00Z", 
                "2026-01-01T00:11:00Z"]
                ),
            "Ticker": "TEST",
            "Top_Bid": [99] * 5,
            "Top_Ask": [101] * 5,
            "Bid_Volume": [10, 15, 16, 20, 21],
            "Ask_Volume": [12, 8, 8, 10, 10],
            "Seconds_Since_Fetch": [None, 60, 60, 480, 60]
        }
    )

    valid, rejected, _ = clean_segment_and_ofi(raw, 90)


    if not rejected.empty:
        raise ValueError("warning: self-test data should not contain rejected rows\ncheck analysis_tools.clean_segment_and_ofi?")

    if valid["Segment"].tolist() != [1,1,1,2,2]:
        raise ValueError(f"warning: self-test segmentation split data unnecessarily:\nsegmentation returned {valid["Segment"].tolist()}, should be [1,1,1,2,2]")

    if not math.isnan(valid.loc[3, "OFI"]):
        raise ValueError(f"warning: self-test OFI should be undefined for row 3 due to gap\nOFI returned {valid.loc[3, 'OFI']}, should be NaN")


    labeled = add_future_return(valid, 1, 1)
    if not pd.isna(labeled.loc[2, "Target_Timestamp"]):
        raise ValueError(f"warning: self-test future target should be undefined for row 2 due to gap\nTarget_Timestamp returned {labeled.loc[2, 'Target_Timestamp']}, should be NaN")


    # all pass, passed
    print("self-test passed")



def main() -> int:
    """
    run the complete small analysis in a clear order

    validate settings, create frozen input copy, call each function,
    save evidence as CSV or JSON in one new output folder


    """

    arguments = parse_arguments()
    if arguments.self_test:
        self_test()
        return 0

    if arguments.input is None:
        raise SystemExit("--input is required unless --self-test is used")

    if arguments.gap_seconds <= 0 or arguments.horizon_minutes <= 0 or (
        arguments.tolerance_seconds < 0 ):

        raise SystemExit("gap and horizon must be positive; tolerance can't be negative")

    if not 0.5 <= arguments.train_fraction < 1:
        raise SystemExit("--train-fraction must be at least 0.5 and less than 1")

    input_path = arguments.input.expanduser().resolve()
    output = arguments.output.expanduser().resolve()

    if not input_path.is_file():
        raise SystemExit(f"input CSV not found: {input_path}")
    
    if output.exists():
        if not arguments.overwrite:
            raise SystemExit(f"output already exists: {output}; use --overwrite deliberately")

        if output == Path(output.anchor) or input_path.is_relative_to(output):
             raise SystemExit("refusing to replace a filesystem root or folder containing the input")

        shutil.rmtree(output)

    output.mkdir(parents=True)

    
    snapshot = output / "input_snapshot.csv"
    shutil.copyfile(input_path, snapshot)
    run_info = {
        "status": "started",
        "source_input": str(input_path),
        "analyzed_snapshot": str(snapshot),
        "input_sha256": sha256(snapshot),
        "gap_seconds": arguments.gap_seconds,
        "horizon_minutes": arguments.horizon_minutes,
        "tolerance_seconds": arguments.tolerance_seconds,
        "train_fraction": arguments.train_fraction,
    }

    try:
        raw = pd.read_csv(snapshot)

        valid, rejected, quality = clean_segment_and_ofi(raw, arguments.gap_seconds)
        labeled = add_future_return(valid, arguments.horizon_minutes, arguments.tolerance_seconds)
        predictions, summary, cutoff = train_and_test(labeled, arguments.train_fraction)

        rejected.to_csv(output / "rejected_rows.csv", index=False)

        labeled.to_csv(output / "analyzed_rows.csv", index=False)
        predictions.to_csv(output / "test_predictions.csv", index=False)

        summary.to_csv(output / "results_summary.csv", index=False)
        save_plot(predictions, output)

        run_info.update({"status": "complete", 
            "quality": quality, 
            "train_test_cutoff_utc": cutoff.isoformat()
            })

    except Exception as error:
        run_info.update({"status": "failed", "error": f"{type(error).__name__}: {error}"})
        raise
    finally:
        (output / "run_info.json").write_text(json.dumps(run_info, indent=2, default=str), encoding="utf-8")
    print(f"complete: {output}")
    return 0


# only automatically run main() if running this file
# prevents running entire script if only needing to import functions

if __name__ == "__main__":
    raise SystemExit(main())
