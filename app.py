import os
import secrets
import re
import logging
import threading
from datetime import datetime, timezone, timedelta
from functools import wraps

import click
from cryptography.fernet import Fernet, InvalidToken
from dotenv import load_dotenv
from flask import Flask, render_template, redirect, url_for, request, jsonify, flash, abort
from flask_login import (
    LoginManager, UserMixin, login_user, logout_user,
    login_required, current_user,
)
from flask_wtf.csrf import CSRFProtect
from sqlalchemy import inspect, text
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from werkzeug.security import generate_password_hash, check_password_hash

from data_source import TwelveDataSource, clear_key_cooldowns
from analyzer import analyze_market
from extensions import db

load_dotenv()

app = Flask(__name__)

secret_key = os.environ.get("SECRET_KEY", "").strip()
if not secret_key:
    if os.environ.get("RENDER") or os.environ.get("FLASK_ENV") == "production":
        raise RuntimeError("Defina SECRET_KEY nas variáveis de ambiente do serviço.")
    secret_key = secrets.token_hex(32)  # temporária, só desenvolvimento local
app.config["SECRET_KEY"] = secret_key

app.config["WTF_CSRF_ENABLED"] = True
app.config["SESSION_COOKIE_HTTPONLY"] = True
app.config["SESSION_COOKIE_SAMESITE"] = "Lax"
app.config["SESSION_COOKIE_SECURE"] = bool(os.environ.get("RENDER"))
app.config["REMEMBER_COOKIE_HTTPONLY"] = True
app.config["REMEMBER_COOKIE_SAMESITE"] = "Lax"
app.config["MAX_CONTENT_LENGTH"] = 1 * 1024 * 1024
app.config["SQLALCHEMY_TRACK_MODIFICATIONS"] = False

raw_db_url = os.environ.get("DATABASE_URL", "").strip().strip('"').strip("'")
if raw_db_url and "://" in raw_db_url:
    if raw_db_url.startswith("postgres://"):
        raw_db_url = raw_db_url.replace("postgres://", "postgresql://", 1)
    if raw_db_url.startswith("postgresql://"):
        raw_db_url = raw_db_url.replace("postgresql://", "postgresql+psycopg2://", 1)
    app.config["SQLALCHEMY_DATABASE_URI"] = raw_db_url
else:
    app.config["SQLALCHEMY_DATABASE_URI"] = "sqlite:///nct_online.db"

csrf = CSRFProtect(app)
db.init_app(app)
login_manager = LoginManager(app)
login_manager.login_view = "login"
login_manager.login_message = "Faça login para continuar."
login_manager.login_message_category = "warning"

encryption_key = os.environ.get("ENCRYPTION_KEY", "").strip()
if encryption_key:
    try:
        cipher = Fernet(encryption_key.encode("utf-8"))
    except (ValueError, TypeError) as exc:
        raise RuntimeError("ENCRYPTION_KEY inválida. Gere uma chave Fernet válida.") from exc
else:
    if os.environ.get("RENDER") or os.environ.get("FLASK_ENV") == "production":
        raise RuntimeError("Defina ENCRYPTION_KEY persistente nas variáveis de ambiente.")
    cipher = Fernet(Fernet.generate_key())
    app.logger.warning("ENCRYPTION_KEY ausente: chave temporária de desenvolvimento em uso.")


def encrypt_secret(value):
    if not value:
        return None
    return cipher.encrypt(value.encode("utf-8")).decode("utf-8")


def decrypt_secret(value):
    if not value:
        return None
    try:
        return cipher.decrypt(value.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError, TypeError):
        app.logger.warning("Não foi possível descriptografar uma credencial; confira ENCRYPTION_KEY.")
        return None


def mask_secret(value):
    if not value:
        return ""
    if len(value) <= 8:
        return "*" * len(value)
    return value[:4] + "*" * (len(value) - 8) + value[-4:]


DEFAULT_PAIRS = ["EUR/USD", "GBP/USD", "USD/JPY", "USD/CHF", "AUD/USD", "USD/CAD", "NZD/USD"]
ALLOWED_TIMEFRAMES = {"1min", "5min", "15min", "30min", "1h"}
API_KEY_FIELDS = ["api_key_1", "api_key_2", "api_key_3", "api_key_4"]
# Padrões iguais aos da versão local (config.json). max_pairs_per_scan e
# pair_filter não são colunas novas: são constantes da varredura, para não
# quebrar o banco existente.
MAX_PAIRS_PER_SCAN = 6
PAIR_FILTER = "major"
DEFAULT_CONFIG = {
    "timeframe": "5min",
    "window_candles": 24,
    "leaders": 4,
    "followers_per_leader": 6,
    "min_similarity": 70.0,
    "closed_candles_only": True,
    "update_seconds": 240,
    "automatic_pairs": True,
    "max_pairs_per_scan": MAX_PAIRS_PER_SCAN,
    "pair_filter": PAIR_FILTER,
    "pairs": list(DEFAULT_PAIRS),
}
# Trava por usuário + registro da última tentativa (em memória, um worker
# com várias threads: o guard protege os dois dicionários).
# A última análise concluída fica no banco (last_analysis_at).
_analysis_locks = {}
_analysis_locks_guard = threading.Lock()
_last_attempt_at = {}


# Teste gratuito: cadastro entra na hora e, 7 dias depois, a conta é
# bloqueada automaticamente UMA única vez. O admin libera no Painel Admin
# e, depois disso, só bloqueio manual. Admin nunca é bloqueado sozinho.
TRIAL_DAYS = 7
TRIAL_EXPIRED_MESSAGE = (
    "Seu período de teste de 7 dias terminou. "
    "Fale com o administrador para reativar seu acesso."
)


class User(UserMixin, db.Model):
    id = db.Column(db.Integer, primary_key=True)
    email = db.Column(db.String(254), unique=True, nullable=False, index=True)
    password_hash = db.Column(db.String(255), nullable=False)
    is_admin = db.Column(db.Boolean, nullable=False, default=False)
    is_active_account = db.Column(db.Boolean, nullable=False, default=True)
    # True depois que o bloqueio automático dos 7 dias já aconteceu (ou
    # quando o admin libera uma conta que já passou dos 7 dias). É isso
    # que garante que o bloqueio automático só acontece uma vez.
    trial_auto_block_done = db.Column(
        db.Boolean, nullable=False, default=False, server_default=db.false()
    )
    created_at = db.Column(db.DateTime(timezone=True), nullable=False, default=lambda: datetime.now(timezone.utc))
    settings = db.relationship("UserSettings", backref="user", uselist=False, cascade="all, delete-orphan")

    def get_id(self):
        return str(self.id)

    @property
    def trial_expires_at(self):
        if not self.created_at:
            return None
        created = self.created_at
        if created.tzinfo is None:
            created = created.replace(tzinfo=timezone.utc)
        return created.astimezone(timezone.utc) + timedelta(days=TRIAL_DAYS)


class UserSettings(db.Model):
    id = db.Column(db.Integer, primary_key=True)
    user_id = db.Column(db.Integer, db.ForeignKey("user.id", ondelete="CASCADE"), unique=True, nullable=False)
    timeframe = db.Column(db.String(10), nullable=False, default="5min")
    window_candles = db.Column(db.Integer, nullable=False, default=24)
    leaders = db.Column(db.Integer, nullable=False, default=4)
    followers_per_leader = db.Column(db.Integer, nullable=False, default=6)
    min_similarity = db.Column(db.Float, nullable=False, default=70.0)
    update_seconds = db.Column(db.Integer, nullable=False, default=240)
    closed_candles_only = db.Column(db.Boolean, nullable=False, default=True)
    automatic_pairs = db.Column(db.Boolean, nullable=False, default=True)
    pairs_json = db.Column(db.JSON, nullable=False, default=lambda: list(DEFAULT_PAIRS))
    api_key_1 = db.Column(db.Text, nullable=True)
    api_key_2 = db.Column(db.Text, nullable=True)
    api_key_3 = db.Column(db.Text, nullable=True)
    api_key_4 = db.Column(db.Text, nullable=True)
    analysis_enabled = db.Column(db.Boolean, nullable=False, default=False)
    last_analysis_at = db.Column(db.DateTime(timezone=True), nullable=True)
    last_analysis_error = db.Column(db.String(500), nullable=True)
    last_results_json = db.Column(db.JSON, nullable=False, default=dict)


def ensure_trial_column():
    """Migração automática e segura da coluna do teste de 7 dias.

    Sem Alembic: se a tabela de usuários já existia sem a coluna nova,
    adiciona com ALTER TABLE (SQLite e Postgres), sem apagar dados.
    Contas existentes ganham False. Rodar de novo não faz nada.
    """
    inspector = inspect(db.engine)
    if "user" not in inspector.get_table_names():
        return
    columns = {column["name"] for column in inspector.get_columns("user")}
    if "trial_auto_block_done" in columns:
        return
    try:
        with db.engine.begin() as connection:
            connection.execute(text(
                'ALTER TABLE "user" ADD COLUMN trial_auto_block_done '
                "BOOLEAN NOT NULL DEFAULT FALSE"
            ))
    except SQLAlchemyError:
        # Outro processo pode ter criado a coluna ao mesmo tempo.
        inspector = inspect(db.engine)
        columns = {column["name"] for column in inspector.get_columns("user")}
        if "trial_auto_block_done" not in columns:
            raise


with app.app_context():
    db.create_all()
    ensure_trial_column()


@login_manager.user_loader
def load_user(user_id):
    try:
        return db.session.get(User, int(user_id))
    except (TypeError, ValueError):
        return None


def trial_expired(user, now=None):
    """True se já passaram os 7 dias desde o cadastro."""
    expires_at = user.trial_expires_at if user else None
    if expires_at is None:
        return False
    return (now or datetime.now(timezone.utc)) >= expires_at


def _mark_trial_auto_block(user, now=None):
    """Bloqueia se venceu o teste e o automático ainda não aconteceu.

    Não faz commit (quem chama decide). Retorna True se bloqueou agora.
    Bloqueio/liberação manual antes do dia 7 não consome o automático:
    a flag só vira True quando o bloqueio automático acontece.
    """
    if (
        not user
        or user.is_admin
        or is_configured_admin_email(user.email)
        or user.trial_auto_block_done
        or not user.is_active_account
        or not trial_expired(user, now)
    ):
        return False
    user.is_active_account = False
    user.trial_auto_block_done = True
    if user.settings:
        user.settings.analysis_enabled = False
    return True


def apply_trial_auto_block(user, now=None):
    """Aplica o bloqueio automático dos 7 dias, com commit. Uma vez só."""
    if not _mark_trial_auto_block(user, now):
        return False
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Erro ao bloquear conta com teste vencido.")
        return False
    return True


def blocked_account_message(user):
    if user and user.trial_auto_block_done and not user.is_admin:
        return TRIAL_EXPIRED_MESSAGE
    return "Esta conta está bloqueada."


@app.before_request
def require_active_account():
    if current_user.is_authenticated:
        # Se o teste vencer com o painel aberto, bloqueia e desloga.
        apply_trial_auto_block(current_user)
        if not current_user.is_active_account:
            message = blocked_account_message(current_user)
            logout_user()
            if request.path.startswith("/api/"):
                return jsonify({"success": False, "error": message}), 403
            flash(message, "danger")
            return redirect(url_for("login"))
    return None


def get_settings(user_id=None):
    uid = user_id if user_id is not None else current_user.id
    settings = UserSettings.query.filter_by(user_id=uid).first()
    if settings is None:
        settings = UserSettings(user_id=uid)
        db.session.add(settings)
        try:
            db.session.commit()
        except IntegrityError:
            # Pedido simultâneo do mesmo usuário criou antes (threads):
            # usa a linha que já existe em vez de dar erro 500.
            db.session.rollback()
            settings = UserSettings.query.filter_by(user_id=uid).first()
    return settings


def settings_to_dict(settings):
    return {
        "timeframe": settings.timeframe,
        "window_candles": settings.window_candles,
        "leaders": settings.leaders,
        "followers_per_leader": settings.followers_per_leader,
        "min_similarity": settings.min_similarity,
        "update_seconds": settings.update_seconds,
        "closed_candles_only": settings.closed_candles_only,
        "automatic_pairs": settings.automatic_pairs,
        "pairs": settings.pairs_json or list(DEFAULT_PAIRS),
        "max_pairs_per_scan": MAX_PAIRS_PER_SCAN,
        "pair_filter": PAIR_FILTER,
    }


def get_user_api_keys(settings):
    return [decrypt_secret(getattr(settings, name)) for name in API_KEY_FIELDS]

def _as_utc(value):
    if value is None:
        return None
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc)


def _lock_for_user(user_id):
    with _analysis_locks_guard:
        return _analysis_locks.setdefault(user_id, threading.Lock())


def _scan_pairs(settings):
    pairs = settings.pairs_json or list(DEFAULT_PAIRS)
    clean = []
    for pair in pairs:
        symbol = str(pair).strip().upper()
        if symbol and symbol not in clean:
            clean.append(symbol)
    if not clean:
        clean = list(DEFAULT_PAIRS)
    # Igual à local: varredura limitada aos 6 primeiros pares.
    return clean[:MAX_PAIRS_PER_SCAN]


def _next_analysis_at(settings):
    if not settings.analysis_enabled:
        return None
    interval = max(30, int(settings.update_seconds or DEFAULT_CONFIG["update_seconds"]))
    candidates = []
    last = _as_utc(settings.last_analysis_at)
    if last:
        candidates.append(last + timedelta(seconds=interval))
    with _analysis_locks_guard:
        attempt = _last_attempt_at.get(settings.user_id)
    if attempt:
        candidates.append(attempt + timedelta(seconds=interval))
    return max(candidates) if candidates else None


def run_analysis_if_due(settings):
    """Analisa só com o painel aberto (consulta ao /api/state).

    Sem thread 24h: se ainda não passou update_seconds desde a última
    análise/tentativa deste usuário, devolve o resultado guardado sem
    chamar a Twelve Data (sem gastar créditos).
    """
    if not settings.analysis_enabled:
        return "desligada"
    now = datetime.now(timezone.utc)
    next_at = _next_analysis_at(settings)
    if next_at and now < next_at:
        return "aguardando"
    lock = _lock_for_user(settings.user_id)
    if not lock.acquire(blocking=False):
        return "coletando"
    try:
        # Reconfere dentro da trava (outra consulta pode ter acabado de rodar).
        db.session.refresh(settings)
        if not settings.analysis_enabled:
            return "desligada"
        now = datetime.now(timezone.utc)
        next_at = _next_analysis_at(settings)
        if next_at and now < next_at:
            return "aguardando"
        with _analysis_locks_guard:
            _last_attempt_at[settings.user_id] = now
        keys = [k.strip() for k in get_user_api_keys(settings)
                if isinstance(k, str) and k.strip() and k.strip() != "••••••••••••••••"]
        if not keys:
            settings.last_analysis_error = "Nenhuma chave de API válida configurada."
            db.session.commit()
            return "erro"
        pairs = _scan_pairs(settings)
        # user_id = escopo do cooldown: chave que bateu no limite é
        # pulada nas próximas coletas deste usuário até o cooldown expirar.
        ds = TwelveDataSource(api_keys=keys, user_id=settings.user_id)
        data = ds.get_candles_batch(
            symbols=pairs,
            interval=settings.timeframe,
            outputsize=int(settings.window_candles),
        ) or {}
        valid_pairs = {s: c for s, c in data.items() if c and len(c) >= 2}
        if not valid_pairs:
            settings.last_analysis_error = (
                ds.last_error or "A Twelve Data não retornou dados suficientes."
            )[:500]
            db.session.commit()
            return "erro"
        result = analyze_market(
            market_data=valid_pairs,
            window=int(settings.window_candles),
            leaders=int(settings.leaders),
            followers_per_leader=int(settings.followers_per_leader),
            min_similarity=float(settings.min_similarity),
        )
        settings.last_results_json = result
        settings.last_analysis_at = datetime.now(timezone.utc)
        settings.last_analysis_error = None
        db.session.commit()
        return "concluida"
    except Exception:
        db.session.rollback()
        app.logger.exception("Erro na análise sob demanda do usuário %s.", settings.user_id)
        try:
            settings.last_analysis_error = "Erro ao coletar/analisar. Confira as chaves e tente novamente."
            db.session.commit()
        except Exception:
            db.session.rollback()
        return "erro"
    finally:
        lock.release()



def admin_required(view):
    @wraps(view)
    @login_required
    def wrapped(*args, **kwargs):
        if not current_user.is_admin:
            abort(403)
        return view(*args, **kwargs)
    return wrapped


def valid_email(email):
    email = (email or "").strip().lower()
    return len(email) <= 254 and re.fullmatch(r"[^@\s]+@[^@\s]+\.[^@\s]+", email) is not None


def is_configured_admin_email(email):
    admin_email = os.environ.get("ADMIN_EMAIL", "").strip().lower()
    return bool(admin_email) and (email or "").strip().lower() == admin_email


def promote_if_configured_admin(user):
    """Promove somente a conta cujo e-mail corresponde ao ADMIN_EMAIL."""
    if user and not user.is_admin and is_configured_admin_email(user.email):
        user.is_admin = True
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Erro ao promover a conta configurada como admin.")


def api_error(message, status=400):
    return jsonify({"success": False, "error": message}), status


@app.route("/")
def index():
    if current_user.is_authenticated:
        return render_template("dashboard.html")
    return redirect(url_for("login"))


@app.route("/register", methods=["GET", "POST"])
def register():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        if not valid_email(email):
            flash("Informe um e-mail válido.", "danger")
        elif len(password) < 12:
            flash("Utilize uma senha com pelo menos 12 caracteres.", "danger")
        elif User.query.filter_by(email=email).first():
            flash("Este e-mail já está cadastrado.", "danger")
        else:
            try:
                user = User(
                    email=email,
                    password_hash=generate_password_hash(password),
                    is_admin=is_configured_admin_email(email),
                )
                db.session.add(user)
                db.session.flush()
                db.session.add(UserSettings(user_id=user.id))
                db.session.commit()
                flash("Conta criada com sucesso! Faça login para continuar.", "success")
                return redirect(url_for("login"))
            except SQLAlchemyError:
                db.session.rollback()
                app.logger.exception("Erro ao criar conta.")
                flash("Não foi possível criar a conta. Tente novamente.", "danger")
    return render_template("register.html")


@app.route("/login", methods=["GET", "POST"])
def login():
    if current_user.is_authenticated:
        return redirect(url_for("index"))
    if request.method == "POST":
        email = request.form.get("email", "").strip().lower()
        password = request.form.get("password", "")
        user = User.query.filter_by(email=email).first()
        if user and check_password_hash(user.password_hash, password):
            promote_if_configured_admin(user)
            # Venceu os 7 dias: bloqueia agora (uma única vez) e avisa.
            apply_trial_auto_block(user)
            if user.is_active_account:
                login_user(user)
                return redirect(url_for("index"))
            if user.trial_auto_block_done and not user.is_admin:
                flash(TRIAL_EXPIRED_MESSAGE, "danger")
                return render_template("login.html")
        flash("E-mail/senha inválidos ou conta bloqueada.", "danger")
    return render_template("login.html")


@app.route("/logout", methods=["GET", "POST"])
@login_required
def logout():
    logout_user()
    flash("Sessão terminada com sucesso.", "info")
    return redirect(url_for("login"))


@app.route("/dashboard")
@login_required
def dashboard():
    settings = UserSettings.query.filter_by(user_id=current_user.id).first()
    has_api_key = bool(settings and any([
        settings.api_key_1, settings.api_key_2,
        settings.api_key_3, settings.api_key_4,
    ]))
    return render_template("dashboard.html", has_api_key=has_api_key)


@app.route('/api/config', methods=['GET', 'POST'])
@login_required
def api_config():
    user_settings = get_settings()

    if request.method == 'POST':
        data = request.get_json(silent=True) or {}
        try:
            timeframe = str(data.get('timeframe', user_settings.timeframe))
            if timeframe not in ALLOWED_TIMEFRAMES:
                return api_error('Timeframe inválido.')
            user_settings.timeframe = timeframe
            user_settings.window_candles = max(2, min(500, int(data.get('window_candles', user_settings.window_candles))))
            user_settings.leaders = max(1, min(20, int(data.get('leaders', user_settings.leaders))))
            user_settings.followers_per_leader = max(1, min(20, int(data.get('followers_per_leader', user_settings.followers_per_leader))))
            user_settings.min_similarity = max(0.0, min(100.0, float(data.get('min_similarity', user_settings.min_similarity))))
            # Mínimo de 30s protege os créditos da chave gratuita.
            user_settings.update_seconds = max(30, min(86400, int(data.get('update_seconds', user_settings.update_seconds))))
            user_settings.closed_candles_only = bool(data.get('closed_candles_only', user_settings.closed_candles_only))
            user_settings.automatic_pairs = bool(data.get('automatic_pairs', user_settings.automatic_pairs))
            if isinstance(data.get('pairs'), list) and data['pairs']:
                user_settings.pairs_json = [str(p).strip().upper() for p in data['pairs'] if str(p).strip()]
        except (TypeError, ValueError):
            db.session.rollback()
            return api_error('Configuração inválida. Confira os números informados.')
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception('Falha ao salvar configurações.')
            return api_error('Não foi possível salvar as configurações.', 500)
        return jsonify({'success': True, 'message': 'Configurações salvas com sucesso!'})

    keys_count = sum([
        1 for k in [user_settings.api_key_1, user_settings.api_key_2, user_settings.api_key_3, user_settings.api_key_4] if k
    ])

    return jsonify({
        'success': True,
        'config': {
            'timeframe': user_settings.timeframe,
            'window_candles': user_settings.window_candles,
            'leaders': user_settings.leaders,
            'followers_per_leader': user_settings.followers_per_leader,
            'min_similarity': user_settings.min_similarity,
            'update_seconds': user_settings.update_seconds,
            'closed_candles_only': user_settings.closed_candles_only,
            'automatic_pairs': user_settings.automatic_pairs,
            'max_pairs_per_scan': MAX_PAIRS_PER_SCAN,
            'pair_filter': PAIR_FILTER,
            'pairs': user_settings.pairs_json or list(DEFAULT_PAIRS),
            'api_keys_count': keys_count,
            'api_keys': [
                {'number': 1, 'configured': bool(user_settings.api_key_1), 'masked_key': mask_secret(get_user_api_keys(user_settings)[0])},
                {'number': 2, 'configured': bool(user_settings.api_key_2), 'masked_key': mask_secret(get_user_api_keys(user_settings)[1])},
                {'number': 3, 'configured': bool(user_settings.api_key_3), 'masked_key': mask_secret(get_user_api_keys(user_settings)[2])},
                {'number': 4, 'configured': bool(user_settings.api_key_4), 'masked_key': mask_secret(get_user_api_keys(user_settings)[3])},
            ]
        }
    })


@app.route("/api/keys/<int:key_num>", methods=["POST"])
@login_required
def save_api_key(key_num):
    if key_num not in range(1, 5):
        return api_error("Número de chave inválido.")
    data = request.get_json(silent=True) or {}
    key_value = data.get("api_key", data.get("key", ""))
    if not isinstance(key_value, str):
        return api_error("Formato de chave inválido.")
    key_value = key_value.strip()
    
    settings = get_settings()
    
    # Se o usuário enviou a máscara, significa que ele não alterou a chave, então mantemos a anterior
    if key_value == "••••••••••••••••" or not key_value:
        return jsonify({"success": True, "message": f"Chave 0{key_num} mantida com sucesso!"})

    if len(key_value) > 500:
        return api_error("A chave informada excede o tamanho permitido.")
        
    setattr(settings, API_KEY_FIELDS[key_num - 1], encrypt_secret(key_value))
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Falha ao salvar a chave %s.", key_num)
        return api_error("Não foi possível salvar a chave.", 500)
    # Chave nova/trocada: limpa o cooldown para ela ser tentada de novo.
    clear_key_cooldowns(current_user.id)
    return jsonify({"success": True, "message": f"Chave 0{key_num} salva com sucesso!"})


def test_one_key(key_num):
    if key_num not in range(1, 5):
        return api_error("Número de chave inválido.")
    
    settings = get_settings()
    data = request.get_json(silent=True) or {}
    key = data.get("api_key", data.get("key", "")).strip()
    
    if not key or key == "••••••••••••••••":
        key = get_user_api_keys(settings)[key_num - 1]

    if not key:
        return jsonify({"success": True, "key_number": key_num, "configured": False, "test_success": False, "message": "Chave não configurada ou não informada."})
    
    try:
        result = TwelveDataSource(api_keys=[key], user_id=current_user.id).test_connection()
        if not isinstance(result, dict):
            result = {"success": bool(result), "message": "Teste concluído."}
        return jsonify({"success": True, "key_number": key_num, "configured": True, "test_success": bool(result.get("success")), "masked_key": mask_secret(key), "message": str(result.get("message", "Teste concluído."))})
    except Exception:
        app.logger.exception("Falha ao testar a chave %s.", key_num)
        return jsonify({"success": True, "key_number": key_num, "configured": True, "test_success": False, "masked_key": mask_secret(key), "message": "Falha no teste de conexão. Confira a chave e tente novamente."})


@app.route("/api/keys/test/<int:key_num>", methods=["POST"])
@login_required
def test_api_key(key_num):
    return test_one_key(key_num)


@app.route("/api/keys/test-all", methods=["POST"])
@login_required
def test_all_api_keys():
    settings = get_settings()
    keys = get_user_api_keys(settings)
    results = []
    for number, key in enumerate(keys, start=1):
        if not key:
            results.append({"key_number": number, "configured": False, "success": False, "message": "Chave não configurada ou não pôde ser descriptografada."})
            continue
        try:
            result = TwelveDataSource(api_keys=[key], user_id=current_user.id).test_connection()
            if not isinstance(result, dict):
                result = {"success": bool(result), "message": "Teste concluído."}
            results.append({"key_number": number, "configured": True, "success": bool(result.get("success")), "masked_key": mask_secret(key), "message": str(result.get("message", "Teste concluído."))})
        except Exception:
            app.logger.exception("Falha ao testar a chave %s.", number)
            results.append({"key_number": number, "configured": True, "success": False, "masked_key": mask_secret(key), "message": "Falha no teste de conexão."})
    return jsonify({"success": True, "results": results})


@app.route("/api/keys/<int:key_num>", methods=["DELETE"])
@login_required
def delete_api_key(key_num):
    if key_num not in range(1, 5):
        return api_error("Número de chave inválido.")
    settings = get_settings()
    setattr(settings, API_KEY_FIELDS[key_num - 1], None)
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Falha ao remover a chave %s.", key_num)
        return api_error("Não foi possível remover a chave.", 500)
    clear_key_cooldowns(current_user.id)
    return jsonify({"success": True, "message": f"Chave 0{key_num} removida."})


@app.route("/api/toggle", methods=["POST"])
@login_required
def api_toggle():
    settings = get_settings()
    data = request.get_json(silent=True) or {}
    requested = data.get("enabled")
    if not isinstance(requested, bool):
        return api_error("Informe enabled como verdadeiro ou falso.")
    keys = get_user_api_keys(settings)
    if requested and not any(keys):
        return api_error("Configure pelo menos uma chave de API válida antes de iniciar.")
    settings.analysis_enabled = requested
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Falha ao alterar estado da análise.")
        return api_error("Não foi possível alterar o estado da análise.", 500)
    return jsonify({"success": True, "enabled": settings.analysis_enabled, "message": "Estado atualizado."})


@app.route("/api/state")
@login_required
def api_state():
    settings = get_settings()
    # Análise sob demanda: só roda com o painel aberto consultando aqui,
    # e só se o intervalo já passou. Consultas repetidas usam o cache.
    run_status = run_analysis_if_due(settings)
    db.session.refresh(settings)
    config = settings_to_dict(settings)
    keys_list = [settings.api_key_1, settings.api_key_2, settings.api_key_3, settings.api_key_4]
    config["api_keys_count"] = sum(1 for k in keys_list if k and k.strip() != "")
    config["api_keys"] = [
        {"number": i + 1, "configured": bool(keys_list[i]),
         "masked_key": mask_secret(get_user_api_keys(settings)[i])}
        for i in range(4)
    ]
    results = settings.last_results_json or {}
    leaders = results.get("leaders", []) if isinstance(results, dict) else results
    next_at = _next_analysis_at(settings)
    if not settings.analysis_enabled:
        status_text = "Análise desligada."
    elif settings.last_analysis_error:
        status_text = "Erro na última coleta."
    elif run_status == "coletando":
        status_text = "Coletando dados do mercado..."
    elif settings.last_analysis_at:
        status_text = "Análise concluída."
    else:
        status_text = "Análise ativada. Aguardando coleta..."
    return jsonify({
        "success": True,
        "user": {"email": current_user.email, "is_admin": current_user.is_admin},
        "config": config,
        "analysis_enabled": settings.analysis_enabled,
        "status": status_text,
        "analysis_status": run_status,
        "last_analysis_at": _as_utc(settings.last_analysis_at).isoformat() if settings.last_analysis_at else None,
        "last_update": _as_utc(settings.last_analysis_at).isoformat() if settings.last_analysis_at else None,
        "next_analysis_at": next_at.isoformat() if next_at else None,
        "next_update": next_at.isoformat() if next_at else None,
        "last_analysis_error": settings.last_analysis_error,
        "error": settings.last_analysis_error,
        "current_batch": _scan_pairs(settings),
        "available_pairs": results.get("available_pairs", _scan_pairs(settings)) if isinstance(results, dict) else _scan_pairs(settings),
        "pairs_count": results.get("symbols_analyzed", 0) if isinstance(results, dict) else 0,
        "leaders": leaders,
        "results": results,
        "last_results_json": results,
    })


@app.route("/admin")
@admin_required
def admin():
    users = User.query.order_by(User.created_at.desc()).all()
    # Varredura: conta vencida já aparece bloqueada na lista, mesmo se a
    # pessoa nunca tentou entrar depois dos 7 dias.
    if any([_mark_trial_auto_block(user) for user in users]):
        try:
            db.session.commit()
        except SQLAlchemyError:
            db.session.rollback()
            app.logger.exception("Erro na varredura de testes vencidos do admin.")
    return render_template("admin.html", users=users)


@app.route("/admin/users/<int:user_id>/status", methods=["POST"])
@admin_required
def admin_user_status(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)
    active = (request.get_json(silent=True) or {}).get("active")
    if not isinstance(active, bool):
        return api_error("Informe active como verdadeiro ou falso.")
    if user.id == current_user.id and not active:
        return api_error("Você não pode bloquear sua própria conta.")
    user.is_active_account = active
    if not active and user.settings:
        user.settings.analysis_enabled = False
    if active and not user.is_admin and trial_expired(user):
        # Liberou conta que já passou dos 7 dias (inclusive se ela estava
        # bloqueada manualmente no dia 7 e o automático não rodou): marca
        # como feito para nunca mais bloquear sozinho, só manualmente.
        user.trial_auto_block_done = True
    try:
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Falha ao alterar conta do usuário %s.", user_id)
        return api_error("Não foi possível alterar a conta.", 500)
    return jsonify({"success": True})


@app.route("/admin/users/<int:user_id>/delete", methods=["POST"])
@admin_required
def admin_user_delete(user_id):
    user = db.session.get(User, user_id)
    if not user:
        abort(404)
    if user.id == current_user.id:
        return api_error("Você não pode excluir sua própria conta.")
    try:
        db.session.delete(user)
        db.session.commit()
    except SQLAlchemyError:
        db.session.rollback()
        app.logger.exception("Falha ao excluir conta do usuário %s.", user_id)
        return api_error("Não foi possível excluir a conta.", 500)
    return jsonify({"success": True})


if __name__ == "__main__":
    port = int(os.environ.get("PORT", 5000))
    app.run(host="0.0.0.0", port=port, debug=False)