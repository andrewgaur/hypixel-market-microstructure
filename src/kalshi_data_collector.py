import requests
import time
import os
import csv
from datetime import datetime, timezone
import gzip
from decimal import Decimal
from uuid import uuid4
from pathlib import Path


"""
multiple orderbook JSON response

{
    "orderbooks": [
        {
            "ticker": "<string>",
            "orderbook_fp": {
                "yes_dollars": [
                    [
                    "0.1500", #PRICE
                    "100.00" #QUANTITY
                    ]
                ],
                "no_dollars": [
                    [
                    "0.1500",
                    "100.00"
                    ]
                ]
            }
        }
    ]
}

if i'm correct,
saved response would be a dictionary of one item, 'orderbooks', which is a list of dictionaries.
each dictionary contains a key 'ticker' that has a saved value with the ticker name string,
also contains a key 'orderbook_fp', which is the orderbook info.
value keyed by 'orderbook_fp' is a dictionary with two keys, 'yes_dollars' and 'no_dollars',
each of which is a list of orders for that side of the ticker. each item in the list of orders is a list that contains
the price and quantity.

"""

# target markets/tickers
TARGET_MARKETS = [
    "KXFEDDECISION-26DEC-H25",
]


query = "&".join(f"tickers={ticker}" for ticker in TARGET_MARKETS)
URL = f"https://external-api.kalshi.com/trade-api/v2/markets/orderbooks?{query}"



DATA_DIR = Path(__file__).resolve().parent.parent / "data" / "kalshi"
DATA_DIR.mkdir(parents = True, exist_ok=True)
# need parents = True to make missing intermediate directories


# need folder for original raw responses from API
# my csv will contain convenient extracted values. raw folder preserves
# response bodies before the script selects/filters anything
RAW_DIR = DATA_DIR / "raw"
RAW_DIR.mkdir(exist_ok = True)


CSV_FILENAME = DATA_DIR / "kalshi_quotes_utc.csv"

# the CSV from the collector must contain these fields.
# helps with finding errors here instead of in failed calculations later
REQUIRED_COLUMNS = ([
    'Timestamp',
    'Ticker',
    'Top_Bid',
    'Top_Ask',
    'Bid_Volume',           # volumes for kalshi data are resting values @ best price
    'Ask_Volume',           # volume 'naming' is residual from bazaar data
    'Seconds_Since_Fetch,'
])

# create csv file w/ headers
# mode = write to make new file


# need to check if the file already exists so it's not overwritten or duplicated
# if it exists, fine, if not, create it and add headers

if not os.path.exists(CSV_FILENAME):
    
    with open(CSV_FILENAME, mode = 'w', newline='') as file:
        writer = csv.writer(file)
    writer.writerow(REQUIRED_COLUMNS)
    print("created new csv file")
else:
    #does exist, do nothing
    print("existing csv file found")

print("tracking started, 'CTRL + C' keyboard interrupt to stop")

# tracking time between fetches

last_fetch_time = None

# sleep time of 60 sec
EXPECTED_INTERVAL = 60
TIMEOUT = 15

# set a warning threshold for interval higher than expected
GAP_THRESHOLD = 90


# need to continuously fetch data from API
# regardless of errors so fetches continue


def test_market_responses():

    # why "KXHIGHNY-24JAN01-T60" empty
    TEST_URL = "https://external-api.kalshi.com/trade-api/v2/markets/orderbooks?tickers=KXFEDDECISION-26DEC-H25"
    response = requests.get(TEST_URL, timeout = TIMEOUT)

    received_at = datetime.now(timezone.utc)
    current_time = received_at.isoformat(timespec="microseconds")

    #check failed http request

    response.raise_for_status()
    data = response.json()

    print(data)

    ob_fp = data["orderbooks"][0]["orderbook_fp"]

    if not ob_fp["no_dollars"] or not ob_fp["yes_dollars"]:
        print("no or yes value empty")

    else:
        no_dollars = ob_fp["no_dollars"]
        yes_dollars = ob_fp["yes_dollars"]

        best_no_pos = list(map(float, no_dollars[-1]))
        best_yes_pos = list(map(float, yes_dollars[-1]))

        best_yes_price, best_yes_qty = (best_yes_pos) if best_yes_pos else (None, None)
        best_no_price, best_no_qty = (best_no_pos) if best_no_pos else (None, None)
        
        top_bid = best_yes_price
        top_ask = Decimal("1.00") - Decimal(str(best_no_price))
        
        bid_vol = best_yes_qty
        ask_vol = best_no_qty
        
        with open(CSV_FILENAME, mode = 'a', newline = '') as file:
            writer = csv.writer(file)
            
            writer.writerow([
                current_time,
                data['orderbooks'][0]['ticker'],
                top_bid,
                top_ask,
                bid_vol,
                ask_vol,
                None,
            ])
        


        print(f"[{current_time}] Best Yes Pos: {best_yes_pos}, Best No Pos: {best_no_pos}, from ticker {data['orderbooks'][0]['ticker']}")
        # print(current_time, price_diff, weighted_price)


# rewritten collection loop
while True:
    try:
        response = requests.get(URL, timeout = TIMEOUT)
        
        """
        INFO: save info abt api request and response
        """
        
        received_at = datetime.now(timezone.utc)
        current_time = received_at.isoformat(timespec="microseconds")
        
        daily_dir = RAW_DIR / received_at.strftime("%Y-%m-%d")
        daily_dir.mkdir(exist_ok = True)
        
        # timestamp and unique id
        # review this !! (?)
        
        filename = (
            received_at.strftime("%Y%m%dT%H%M%S_%fZ")
            + "_"
            + uuid4().hex
            + ".body.gz"
        )
        raw_data_path = daily_dir / filename
        
        # save original api response before doing anything
        # string "xb" creates new file, won't overwrite if one exists already
        
        with raw_data_path.open("xb") as raw_file:
            with gzip.GzipFile(fileobj=raw_file, mode="wb") as compressed:
                compressed.write(response.content)
                
        
        """
        notes to self:
        The .body.gz extension means a compressed response body. Successful responses
        contain JSON, but an error response might contain something else. Saving first
        preserves either one

        If a request fails before any response arrives, there is nothing to save, so
        the existing exception handler will print the error
        """
        
        """ DATA: save and sort data """
        

        # have to avoid failed http responses
        # otherwise will break with an error when converting to json
        response.raise_for_status()
        
        
        if response.status_code in [200]:
            """ API response checks """
            
            # json into python dict
            data = response.json()
            
            now = time.time()
            
            if last_fetch_time is None:
                gap_sec = None
                # include case for first successful fetch
            
            else:
                gap_sec = now - last_fetch_time
                if gap_sec > GAP_THRESHOLD:
                    print(f"[{current_time}] warning: {gap_sec:.0f}s since last fetch, expected ~{EXPECTED_INTERVAL}s")
            
            last_fetch_time = now
            
            # save to csv, append mode for new rows
            
            with open(CSV_FILENAME, mode = 'a', newline = '') as file:
                writer = csv.writer(file)
                
                # go through each ticker in TARGET_MARKETS
                # easier to look through each and save individually
                # than saving multiple at once
                
                for ticker in TARGET_MARKETS:
                    
                    ticker_pos = TARGET_MARKETS.index(ticker)
                    
                    if ticker not in data["orderbooks"][ticker_pos]["ticker"]:
                        print(f"[{current_time}] WARNING '{ticker}' not in API response (check ID?)")
                        continue
                    
                    ob_fp = data["orderbooks"][ticker_pos]["orderbook_fp"]
                
                    if not ob_fp["no_dollars"] or not ob_fp["yes_dollars"]:
                        print(f"[{current_time}] WARNING: no or yes value empty")
                
                    else:
                        no_dollars = ob_fp["no_dollars"]
                        yes_dollars = ob_fp["yes_dollars"]
                
                        best_no_pos = list(map(float, no_dollars[-1]))
                        best_yes_pos = list(map(float, yes_dollars[-1]))
                
                        best_yes_price, best_yes_qty = (best_yes_pos) if best_yes_pos else (None, None)
                        best_no_price, best_no_qty = (best_no_pos) if best_no_pos else (None, None)
                        
                        top_bid = Decimal(str(best_yes_price))
                        top_ask = Decimal("1.00") - Decimal(str(best_no_price))
                        
                        bid_vol = best_yes_qty
                        ask_vol = best_no_qty


                        # make sure for no crossed quotes or missing values
                        # to prevent breaking when saving to csv

                        if top_bid is None or top_ask is None:
                            print(f"[{current_time}] Skipping {ticker}: missing bid or ask")
                            continue
                        
                        if top_bid > top_ask:
                            print(f"[{current_time}] Skipping {ticker}: crossed quotes")
                            continue


                        writer.writerow([
                            current_time,
                            data['orderbooks'][ticker_pos]['ticker'],
                            top_bid,
                            top_ask,
                            bid_vol,
                            ask_vol,
                            gap_sec,
                        ])

                        # will confirm correctly saved data to csv if no errors
                        print(f"[{current_time}] quote saved for {ticker}")
        
    except Exception as e:
        print(f"error: {e}")
    
    time.sleep(60)