import atexit
from pathlib import Path

from dotenv import load_dotenv
from flask import Flask

from binance_bot.infra.logger import setup_logging
from binance_bot.infra.storage import Storage
from binance_bot.services.engine import TradingEngine
from binance_bot.web.routes import bp


def create_app(
    storage: Storage | None = None,
    engine: TradingEngine | None = None,
) -> Flask:
    """Flask 应用工厂，支持依赖注入且无模块导入副作用。"""
    load_dotenv()
    setup_logging()

    base_dir = Path(__file__).resolve().parent
    app = Flask(
        __name__,
        template_folder=str(base_dir / "templates"),
        static_folder=str(base_dir / "static"),
    )

    db = storage or Storage()
    trading_engine = engine or TradingEngine(storage=db)
    app.extensions["storage"] = db
    app.extensions["engine"] = trading_engine
    app.register_blueprint(bp)
    atexit.register(trading_engine.shutdown)
    return app
