import json
import queue
from dataclasses import asdict

from flask import Blueprint, Response, current_app, jsonify, render_template, request, stream_with_context

bp = Blueprint("main", __name__)


def _engine():
    return current_app.extensions["engine"]


@bp.get("/")
def index():
    return render_template("index.html", active_page="trade")


@bp.get("/backtest")
def backtest_page():
    return render_template("backtest.html", active_page="backtest")


@bp.get("/records")
def records_page():
    return render_template("records.html", active_page="records")


@bp.get("/settings")
def settings_page():
    return render_template("settings.html", active_page="settings")


@bp.get("/api/state")
def api_state():
    force_refresh = request.args.get("refresh") == "1"
    state = _engine().get_dashboard_state(force_refresh=force_refresh)
    return jsonify({"ok": True, **state})


@bp.get("/api/stream")
def api_stream():
    engine = _engine()

    def generate():
        q = engine.subscribe_events()
        try:
            initial = engine.get_dashboard_state(force_refresh=False)
            yield f"event: state\ndata: {json.dumps(initial, ensure_ascii=False)}\n\n"
            while True:
                try:
                    frame = q.get(timeout=15.0)
                    if frame is None:
                        break
                    yield frame
                except queue.Empty:
                    yield ": ping\n\n"
        except GeneratorExit:
            pass
        finally:
            engine.unsubscribe_events(q)

    return Response(
        stream_with_context(generate()),
        mimetype="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "X-Accel-Buffering": "no",
            "Connection": "keep-alive",
        },
    )


@bp.post("/api/watchlist/select")
def api_watchlist_select():
    body = request.get_json(silent=True) or {}
    try:
        cfg = _engine().select_symbol(body.get("symbol", ""), body.get("market", "spot"))
        return jsonify({"ok": True, "config": asdict(cfg)})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/watchlist/add")
def api_watchlist_add():
    body = request.get_json(silent=True) or {}
    try:
        watchlist = _engine().add_watchlist_item(
            body.get("symbol", ""),
            body.get("market", "spot"),
            body.get("label", ""),
        )
        return jsonify({"ok": True, "watchlist": watchlist})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/watchlist/remove")
def api_watchlist_remove():
    body = request.get_json(silent=True) or {}
    try:
        watchlist = _engine().remove_watchlist_item(
            body.get("symbol", ""),
            body.get("market", "spot"),
        )
        return jsonify({"ok": True, "watchlist": watchlist})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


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


@bp.post("/api/trade/open")
def api_trade_open():
    body = request.get_json(silent=True) or {}
    side = body.get("side", "LONG")
    try:
        order = _engine().manual_open(side)
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/trade/close")
def api_trade_close():
    body = request.get_json(silent=True) or {}
    symbol = body.get("symbol")
    try:
        order = _engine().manual_close(symbol=symbol)
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/trade/buy")
def api_trade_buy():
    try:
        order = _engine().manual_open("LONG")
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/trade/sell")
def api_trade_sell():
    try:
        order = _engine().manual_close()
        return jsonify({"ok": True, "order": order})
    except ValueError as exc:
        return jsonify({"ok": False, "error": str(exc)}), 400
    except Exception as exc:
        return jsonify({"ok": False, "error": str(exc)}), 500


@bp.post("/api/risk/reset-halt")
def api_risk_reset_halt():
    try:
        risk_state = _engine().resume_from_halt()
        return jsonify({"ok": True, "risk_state": risk_state})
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
        _engine()._logger.warning("回测失败: %s", exc)
        return jsonify({"ok": False, "error": str(exc)}), 500
