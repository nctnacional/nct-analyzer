import os
import time
import logging
import requests

try:
    from dotenv import load_dotenv
    load_dotenv()
except Exception:
    pass

logger = logging.getLogger(__name__)


class TwelveDataSource:
    """Coleta Twelve Data igual à versão local, usando as chaves do usuário.

    Na versão online as chaves vêm do cadastro de cada usuário (já
    descriptografadas pelo app.py). Sem chaves informadas, mantém a
    compatibilidade local lendo TWELVE_DATA_API_KEY_1..4 / TWELVE_DATA_API_KEY
    do ambiente. Nenhuma chave é registrada em log.
    """

    BASE_URL = "https://api.twelvedata.com"

    def __init__(self, api_keys=None, timeout=20):
        self.timeout = timeout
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

        attempted_indexes = set()

        for attempt in range(
            max_attempts
        ):

            key_index = (
                self.current_key_index
            )

            # ----------------------------------------------------
            # Evita repetir a mesma chave dentro da mesma tentativa
            # ----------------------------------------------------

            if key_index in attempted_indexes:

                switched = self._switch_key()

                if not switched:

                    break

                key_index = (
                    self.current_key_index
                )

            attempted_indexes.add(
                key_index
            )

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


                            if (
                                self._should_failover(
                                    response=response,
                                    error_data=data
                                )
                                and attempt + 1 < max_attempts
                            ):

                                self._switch_key()

                                continue

                            raise RuntimeError(
                                self.last_error
                            )

                    # --------------------------------------------
                    # SUCESSO
                    # --------------------------------------------

                    self.last_error = None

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

                if (
                    self._should_failover(
                        response=response,
                        error_data=data
                    )
                    and attempt + 1 < max_attempts
                ):

                    self._switch_key()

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


                if (
                    self._should_failover(
                        exception=error
                    )
                    and attempt + 1 < max_attempts
                ):

                    self._switch_key()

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
