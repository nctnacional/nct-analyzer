import hashlib
import os
import threading
import time
import logging
import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

logger = logging.getLogger(__name__)

# Cooldown de chaves em memória do processo: {(escopo, hash_da_chave): expira_em}
# Escopo = user_id na versão online (cada usuário só pula as próprias chaves).
# Só o hash da chave é guardado, nunca o valor. Reiniciar o serviço zera.
_key_cooldowns = {}
_key_cooldowns_lock = threading.Lock()

# Limite por minuto/quota: pula a chave por um tempo e usa a próxima.
COOLDOWN_SECONDS = 15 * 60
# Mensagem indicando limite diário: pula por mais tempo.
COOLDOWN_DAILY_SECONDS = 6 * 60 * 60


def _key_hash(key):
    return hashlib.sha256(key.encode("utf-8")).hexdigest()


def clear_key_cooldowns(scope):
    """Limpa o cooldown de um usuário (ex.: ao salvar/remover chave)."""
    with _key_cooldowns_lock:
        for registry_key in [k for k in _key_cooldowns if k[0] == scope]:
            del _key_cooldowns[registry_key]


class TwelveDataSource:
    """Coleta Twelve Data igual à versão local, usando as chaves do usuário.

    Na versão online as chaves vêm do cadastro de cada usuário (já
    descriptografadas pelo app.py). Sem chaves informadas, mantém a
    compatibilidade local lendo TWELVE_DATA_API_KEY_1..4 / TWELVE_DATA_API_KEY
    do ambiente. Nenhuma chave é registrada em log.
    """

    BASE_URL = "https://api.twelvedata.com"

    def __init__(self, api_keys=None, timeout=20, user_id=None):
        self.timeout = timeout
        # Escopo do cooldown: usuário na versão online, "local" fora dela.
        self.cooldown_scope = user_id if user_id is not None else "local"
        self._bypass_cooldown = False
        if api_keys is None:
            api_keys = self._load_api_keys()
        self.api_keys = list(dict.fromkeys(
            key.strip() for key in (api_keys or [])
            if isinstance(key, str) and key.strip()
        ))
        self.current_key_index = 0
        self.session = requests.Session()
        self.last_error = None
        self.last_status = None

    def set_api_keys(self, api_keys):
        self.api_keys = list(dict.fromkeys(
            key.strip() for key in (api_keys or [])
            if isinstance(key, str) and key.strip()
        ))
        self.current_key_index = 0
        self.last_error = None
        self.last_status = None

    @staticmethod
    def mask_key(key):
        if not key:
            return ""
        if len(key) <= 8:
            return "*" * len(key)
        return key[:4] + "*" * (len(key) - 8) + key[-4:]

    # ============================================================
    # CARREGA ATÉ 4 CHAVES
    # ============================================================

    def _load_api_keys(self):

        keys = []

        # --------------------------------------------------------
        # NOVO PADRÃO
        # TWELVE_DATA_API_KEY_1
        # TWELVE_DATA_API_KEY_2
        # TWELVE_DATA_API_KEY_3
        # TWELVE_DATA_API_KEY_4
        # --------------------------------------------------------

        for number in range(1, 5):

            key = os.getenv(
                f"TWELVE_DATA_API_KEY_{number}",
                ""
            ).strip()

            if key and key not in keys:

                keys.append(key)

        # --------------------------------------------------------
        # COMPATIBILIDADE COM A CHAVE ANTIGA
        #
        # TWELVE_DATA_API_KEY=...
        #
        # Se ela existir e ainda não estiver na lista,
        # também será utilizada.
        # --------------------------------------------------------

        old_key = os.getenv(
            "TWELVE_DATA_API_KEY",
            ""
        ).strip()

        if old_key and old_key not in keys:

            keys.append(old_key)

        return keys

    # ============================================================
    # MÁSCARA DA CHAVE
    # ============================================================

    def _masked_key(self, key):

        if not key:
            return "—"

        if len(key) <= 8:

            return "********"

        return (
            key[:4]
            + "..."
            + key[-4:]
        )

    # ============================================================
    # CHAVE ATUAL
    # ============================================================

    def _current_key(self):

        return self.api_keys[
            self.current_key_index
        ]

    # ============================================================
    # TROCA PARA A PRÓXIMA CHAVE
    # ============================================================

    def _switch_key(self):

        if len(self.api_keys) <= 1:

            return False

        old_index = self.current_key_index

        self.current_key_index = (
            self.current_key_index + 1
        ) % len(self.api_keys)




        return True

    # ============================================================
    # COOLDOWN: LEMBRA QUAL CHAVE JÁ BATEU NO LIMITE
    # ============================================================

    def _cooldown_expiry(self, key):
        with _key_cooldowns_lock:
            return _key_cooldowns.get((self.cooldown_scope, _key_hash(key)))

    def _mark_cooldown(self, key, seconds):
        if not seconds:
            return
        with _key_cooldowns_lock:
            _key_cooldowns[(self.cooldown_scope, _key_hash(key))] = (
                time.monotonic() + seconds
            )

    def _clear_cooldown(self, key):
        with _key_cooldowns_lock:
            _key_cooldowns.pop((self.cooldown_scope, _key_hash(key)), None)

    def _attempt_order(self):
        """Ordem de tentativa: chaves livres primeiro, cooldown por último.

        Assim, se a API 01 acabou numa coleta, a próxima coleta começa
        direto na API 02. Se todas estiverem em cooldown, tenta mesmo
        assim, começando pela que expira antes (não trava a análise).
        """
        total = len(self.api_keys)
        rotated = [
            (self.current_key_index + offset) % total
            for offset in range(total)
        ]
        if self._bypass_cooldown:
            return rotated
        now = time.monotonic()
        available = []
        cooling = []
        for index in rotated:
            expiry = self._cooldown_expiry(self.api_keys[index])
            if expiry is None or expiry <= now:
                if expiry is not None:
                    self._clear_cooldown(self.api_keys[index])
                available.append(index)
            else:
                cooling.append((expiry, index))
        cooling.sort()
        return available + [index for _, index in cooling]

    def _cooldown_seconds_for(self, response=None, error_data=None):
        """Segundos de cooldown para erro de limite/quota; None se não for.

        Erro de rede/timeout não entra aqui (não marca cooldown).
        """
        status = response.status_code if response is not None else None
        text = ""
        if isinstance(error_data, dict):
            text = " ".join(
                str(error_data.get(field, ""))
                for field in ("status", "message", "code")
            ).lower()
        daily_words = ("per day", "daily", "day limit", "credits per day")
        limit_words = (
            "limit", "quota", "rate", "too many", "credits",
            "api key", "apikey", "invalid api", "unauthorized",
            "forbidden", "permission",
        )
        if any(word in text for word in daily_words):
            return COOLDOWN_DAILY_SECONDS
        if status in (401, 403, 429) or any(word in text for word in limit_words):
            return COOLDOWN_SECONDS
        return None

    # ============================================================
    # VERIFICA SE O ERRO PERMITE FAILOVER
    # ============================================================

    def _should_failover(
        self,
        response=None,
        error_data=None,
        exception=None
    ):

        # --------------------------------------------------------
        # ERROS HTTP
        # --------------------------------------------------------

        if response is not None:

            status = response.status_code

            if status in [
                401,  # Unauthorized
                403,  # Forbidden
                429   # Too Many Requests
            ]:

                return True

        # --------------------------------------------------------
        # ERROS RETORNADOS NO JSON
        # --------------------------------------------------------

        if isinstance(error_data, dict):

            status = str(
                error_data.get(
                    "status",
                    ""
                )
            ).lower()

            message = str(
                error_data.get(
                    "message",
                    ""
                )
            ).lower()

            code = str(
                error_data.get(
                    "code",
                    ""
                )
            ).lower()

            text = (
                status
                + " "
                + message
                + " "
                + code
            )

            failover_words = [

                "limit",

                "quota",

                "rate",

                "too many",

                "credits",

                "api key",

                "apikey",

                "invalid api",

                "unauthorized",

                "forbidden",

                "permission"

            ]

            for word in failover_words:

                if word in text:

                    return True

        # --------------------------------------------------------
        # ERROS DE CONEXÃO
        #
        # Um erro de rede não significa necessariamente que a
        # chave acabou. Mesmo assim, podemos tentar outra chave
        # caso existam várias.
        # --------------------------------------------------------

        if exception is not None:

            if isinstance(
                exception,
                (
                    requests.Timeout,
                    requests.ConnectionError
                )
            ):

                return True

        return False

    # ============================================================
    # REQUISIÇÃO PRINCIPAL
    # ============================================================

    def _request(
        self,
        endpoint,
        params=None,
        max_attempts=None
    ):

        if params is None:

            params = {}

        total_keys = len(
            self.api_keys
        )

        if total_keys == 0:
            self.last_error = "Nenhuma chave da Twelve Data foi configurada."
            self.last_status = None
            raise RuntimeError(self.last_error)

        if max_attempts is None:

            max_attempts = total_keys

        max_attempts = max(
            1,
            min(
                int(max_attempts),
                total_keys
            )
        )

        last_exception = None

        # Chaves livres primeiro (pula as que já bateram no limite e
        # estão em cooldown); cooldown só é tentado se não sobrar outra.
        attempt_order = self._attempt_order()[:max_attempts]

        for attempt, key_index in enumerate(attempt_order):

            self.current_key_index = key_index

            key = self.api_keys[
                key_index
            ]

            request_params = dict(
                params
            )

            request_params["apikey"] = key

            url = (
                self.BASE_URL
                + "/"
                + endpoint.lstrip("/")
            )



            try:

                response = self.session.get(
                    url,
                    params=request_params,
                    timeout=self.timeout
                )
                self.last_status = response.status_code

                # ------------------------------------------------
                # Tenta interpretar JSON
                # ------------------------------------------------

                try:

                    data = response.json()

                except ValueError:

                    data = {}

                # ------------------------------------------------
                # HTTP OK
                # ------------------------------------------------

                if response.ok:

                    # --------------------------------------------
                    # Twelve Data pode devolver HTTP 200 contendo
                    # status/error dentro do JSON.
                    # --------------------------------------------

                    if isinstance(
                        data,
                        dict
                    ):

                        status = str(
                            data.get(
                                "status",
                                ""
                            )
                        ).lower()

                        if status == "error":

                            self.last_error = (
                                data.get(
                                    "message"
                                )
                                or
                                data.get(
                                    "code"
                                )
                                or
                                "Erro retornado pela Twelve Data."
                            )

                            # Limite/quota: marca cooldown para as
                            # próximas coletas pularem esta chave.
                            self._mark_cooldown(
                                key,
                                self._cooldown_seconds_for(
                                    response=response,
                                    error_data=data
                                )
                            )

                            if (
                                self._should_failover(
                                    response=response,
                                    error_data=data
                                )
                                and attempt + 1 < len(attempt_order)
                            ):

                                continue

                            raise RuntimeError(
                                self.last_error
                            )

                    # --------------------------------------------
                    # SUCESSO
                    # --------------------------------------------

                    self.last_error = None
                    self._clear_cooldown(key)

                    return data

                # ------------------------------------------------
                # ERRO HTTP
                # ------------------------------------------------

                self.last_error = (
                    data.get(
                        "message"
                    )
                    if isinstance(
                        data,
                        dict
                    )
                    else None
                )

                if not self.last_error:

                    self.last_error = (
                        f"HTTP {response.status_code}"
                    )


                # ------------------------------------------------
                # FAILOVER
                # ------------------------------------------------

                # 429/limite/quota: marca cooldown para as próximas
                # coletas irem direto para a próxima chave.
                self._mark_cooldown(
                    key,
                    self._cooldown_seconds_for(
                        response=response,
                        error_data=data
                    )
                )

                if (
                    self._should_failover(
                        response=response,
                        error_data=data
                    )
                    and attempt + 1 < len(attempt_order)
                ):

                    continue

                raise RuntimeError(
                    self.last_error
                )

            except (
                requests.Timeout,
                requests.ConnectionError
            ) as error:

                last_exception = error

                self.last_error = str(
                    error
                )


                # Erro de rede não marca cooldown: a chave pode estar boa.
                if (
                    self._should_failover(
                        exception=error
                    )
                    and attempt + 1 < len(attempt_order)
                ):

                    time.sleep(0.5)

                    continue

                raise RuntimeError(
                    "Falha de conexão com a Twelve Data: "
                    + str(error)
                )

        # ========================================================
        # SE CHEGOU AQUI, TODAS AS TENTATIVAS FALHARAM
        # ========================================================

        if last_exception is not None:

            raise RuntimeError(
                "Todas as chaves disponíveis falharam. "
                + str(last_exception)
            )

        raise RuntimeError(
            self.last_error
            or
            "Todas as chaves disponíveis falharam."
        )

    # ============================================================
    # CONVERSÃO DOS VALORES
    # ============================================================

    def _parse_values(
        self,
        values
    ):

        candles = []

        if not values:

            return candles

        for item in values:

            try:

                timestamp = (
                    item.get("datetime")
                    or item.get("timestamp")
                    or item.get("date")
                )

                open_price = float(
                    item["open"]
                )

                high_price = float(
                    item["high"]
                )

                low_price = float(
                    item["low"]
                )

                close_price = float(
                    item["close"]
                )

                volume = item.get(
                    "volume",
                    0
                )

                try:

                    volume = float(
                        volume
                    )

                except Exception:

                    volume = 0.0

                candles.append({

                    "datetime":
                        timestamp,

                    "open":
                        open_price,

                    "high":
                        high_price,

                    "low":
                        low_price,

                    "close":
                        close_price,

                    "volume":
                        volume

                })

            except (
                KeyError,
                TypeError,
                ValueError
            ) as error:


                continue

        # --------------------------------------------------------
        # Twelve Data normalmente entrega do mais recente para o
        # mais antigo. O Analyzer trabalha melhor cronologicamente.
        # --------------------------------------------------------

        candles.reverse()

        return candles

    # ============================================================
    # CANDLES DE UM ATIVO
    # ============================================================

    def get_candles(
        self,
        symbol,
        interval="5min",
        outputsize=12
    ):

        params = {

            "symbol":
                symbol,

            "interval":
                interval,

            "outputsize":
                int(outputsize),

            "format":
                "JSON"

        }

        data = self._request(
            "time_series",
            params=params
        )

        if not isinstance(
            data,
            dict
        ):

            return []

        values = data.get(
            "values",
            []
        )

        return self._parse_values(
            values
        )

    # ============================================================
    # CANDLES EM LOTE
    #
    # Mantém a interface utilizada pelo app.py atual:
    #
    # get_candles_batch(
    #     symbols=pairs,
    #     interval=timeframe,
    #     outputsize=window
    # )
    # ============================================================

    def get_candles_batch(
        self,
        symbols,
        interval="5min",
        outputsize=12
    ):

        result = {}

        if not symbols:

            return result





        # --------------------------------------------------------
        # Cada ativo é consultado separadamente.
        #
        # Se uma chave atingir limite durante a coleta, _request()
        # troca automaticamente para a próxima.
        # --------------------------------------------------------

        for symbol in symbols:

            try:

                candles = self.get_candles(
                    symbol=symbol,
                    interval=interval,
                    outputsize=outputsize
                )

                if candles:

                    result[symbol] = candles


                else:
                    logger.warning("Sem dados para %s", symbol)

            except Exception as error:



                # ------------------------------------------------
                # Continua para o próximo ativo.
                # Não derruba toda a análise porque um único par
                # falhou.
                # ------------------------------------------------

                continue


        return result

    # ============================================================
    # LISTA DE PARES FOREX
    # ============================================================

    def get_forex_pairs(self):

        try:

            data = self._request(
                "forex_pairs"
            )

            if not isinstance(
                data,
                dict
            ):

                return []

            pairs = data.get(
                "data",
                []
            )

            result = []

            for item in pairs:

                if isinstance(
                    item,
                    dict
                ):

                    symbol = (
                        item.get("symbol")
                        or item.get("name")
                    )

                else:

                    symbol = str(
                        item
                    )

                if symbol:

                    result.append(
                        symbol
                    )

            return result

        except Exception as error:



            return []

    # ============================================================
    # TESTE DA CONEXÃO
    # ============================================================

    def test_connection(self, api_key=None):
        """Testa uma chave (ou as chaves da instância) sem expor a chave."""
        keys = [api_key.strip()] if isinstance(api_key, str) and api_key.strip() else list(self.api_keys)
        if not keys:
            return {"success": False, "message": "Informe uma chave da Twelve Data."}
        original_keys = self.api_keys
        original_index = self.current_key_index
        try:
            self.api_keys = keys
            self.current_key_index = 0
            # Teste é daquela chave específica: ignora cooldown.
            # Sucesso limpa o cooldown dela; limite marca de novo.
            self._bypass_cooldown = True
            data = self._request(
                "time_series",
                params={
                    "symbol": "EUR/USD",
                    "interval": "5min",
                    "outputsize": 2,
                    "format": "JSON",
                },
            )
            if isinstance(data, dict) and data.get("values"):
                return {"success": True, "message": "Conexão com a Twelve Data confirmada."}
            return {"success": False, "message": self.last_error or "Não foi possível validar a chave."}
        except Exception as error:
            return {"success": False, "message": str(error) or "Falha no teste de conexão."}
        finally:
            self._bypass_cooldown = False
            self.api_keys = original_keys
            self.current_key_index = original_index if original_keys else 0

    def test_all_keys(self):
        results = []
        for index, key in enumerate(list(self.api_keys), start=1):
            result = self.test_connection(api_key=key)
            results.append({
                "key_number": index,
                "masked_key": self.mask_key(key),
                "success": bool(result.get("success")),
                "message": result.get("message", ""),
            })
        return results


if __name__ == "__main__":
    source = TwelveDataSource()
    print("Quantidade de chaves:", len(source.api_keys))
    print(source.test_connection()["message"])
