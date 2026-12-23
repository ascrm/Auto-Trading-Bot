from dataclasses import asdict

from flask import Blueprint, current_app, jsonify, render_template, request

bp = Blueprint("main", __name__)


def _engine():
    return current_app.extensions["engine"]


@bp.get("/")
def index():
    return render_template("index.html")


@bp.get("/api/state")
def api_state():
    force_refresh = request.args.get("refresh") == "1"
    state = _engine().get_dashboard_state(force_refresh=force_refresh)
    return jsonify({"ok": True, **state})


@bp.post("/api/bot/start")
def api_bot_start():
    try:
        res = _engine().start()
        return jsonify({"ok": True, **res})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/bot/stop")
def api_bot_stop():
    res = _engine().stop()
    return jsonify({"ok": True, **res})


@bp.post("/api/bot/step")
def api_bot_step():
    try:
        res = _engine().run_once()
        return jsonify({"ok": True, **res})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/trade/buy")
def api_trade_buy():
    body = request.get_json(silent=True) or {}
    amount = body.get("usdt_amount")
    try:
        order = _engine().manual_buy(usdt_amount=amount)
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/trade/sell")
def api_trade_sell():
    try:
        order = _engine().manual_sell()
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/config")
def api_config():
    body = request.get_json(silent=True) or {}
    confirm_live = bool(body.get("confirm_live"))
    try:
        cfg = _engine().update_config(body, confirm_live=confirm_live)
        return jsonify({"ok": True, "config": asdict(cfg)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/paper/reset")
def api_paper_reset():
    try:
        wallet = _engine().reset_paper()
        return jsonify({"ok": True, "wallet": wallet})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/backtest")
def api_backtest():
    body = request.get_json(silent=True) or {}
    try:
        result = _engine().run_backtest(body)
        return jsonify({"ok": True, **result})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500
