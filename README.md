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
   - `1` registers now and keeps trying until it gets them: every 2s while a gym is open, every 5s while none are. Press Ctrl+C to stop.
   - `2` waits for an opening time you enter, like `12:30`, then checks every 2s for 5 minutes. Use this one when you know the time.

If VTOP gets slow or rate-limits it, the script waits longer between tries instead of crashing.

You don't need VTOP open in your browser. Keep the terminal open and the Mac awake until it finishes.

To change which gyms it takes, or their order, edit `PRIORITY_FACILITIES` at the top of `main.py`.
