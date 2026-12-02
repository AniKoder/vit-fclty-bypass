# vit-fclty-bypass

Auto-registers VTOP gym slots in priority order: FITTY Stag, FITTY, Indoor, then Trendset. It skips every other facility.

## Setup (once)

```bash
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

## Run

```bash
caffeinate -i ./.venv/bin/python main.py
```

1. Enter your VTOP username and password. They are saved locally for next time.
2. Pick a mode:
   - `1` checks every 5s until it gets the gyms.
   - `2` waits for an opening time you enter, like `12:30`. Use this one when you know the time.
   - `3` registers right now and keeps retrying every 2s until it gets them. Press Ctrl+C to stop.

You don't need VTOP open in your browser. Keep the terminal open and the Mac awake until it finishes.

To change which gyms it takes, or their order, edit `PRIORITY_FACILITIES` at the top of `main.py`.
