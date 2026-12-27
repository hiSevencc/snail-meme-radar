import os, tempfile, time, json, subprocess
from pathlib import Path
from unittest.mock import patch
import radar, public_observation as obs

with tempfile.TemporaryDirectory() as tmp, patch.dict(os.environ, {"HOME": tmp}, clear=True):
    root = Path(tmp)
    ca = "A" * 44

    def feed(args, *unused, **kw):
        assert args[1] in ("token", "market", "track", "portfolio")
        chain = args[args.index("--chain") + 1]
        data = {"rank": []}
        if args[2] == "signal":
            data = (
                []
                if chain == "bsc"
                else [
                    dict(token_address=ca, signal_type=k, trigger_at=int(time.time()) - age, liquidity=1)
                    for k, age in [(12, 700), (20, 1)]
                ]
            )
        return subprocess.CompletedProcess(args, 0, json.dumps(data), "")

    with patch.object(obs, "read_run", feed), patch.object(radar, "channel_send", side_effect=AssertionError):
        r = radar.scan(root, False)
        for c in ("bsc", "sol"):
            assert "error" not in r[c], r[c]
        assert r["sol"]["source_rejects"] == {"explicit_source_liquidity_below_30000": 1}, r["sol"]
        assert not r["sent"]
        assert obs.sol_fields({"price": 1, "ignored": 2}) == {"price": 1}
        assert radar.early(root, False) in ("pending", "unknown", "unavailable")
    with (
        patch.dict(os.environ, {"TG_CHAT_ID": "-123"}),
        patch.object(obs, "official_review", return_value={"allow": True}),
    ):
        sent = []

        def receipt():
            sent.append(1)
            return dict(chat_id="-123", message_id=1, date=int(time.time()))

        assert obs.publish("sol", ca, {}, receipt)
        assert not obs.publish("sol", ca, {}, receipt) and len(sent) == 1
        assert not obs.publish("sol", "B" * 44, {}, lambda: False)
        assert not obs.publish("sol", "B" * 44, {}, receipt) and len(sent) == 1
    try:
        obs.read_weight(["swap", "x"])
    except ValueError:
        pass
    else:
        raise AssertionError("non-read accepted")
print("offline OK")
