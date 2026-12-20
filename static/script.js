"use strict";

document.addEventListener("DOMContentLoaded", () => {
    const $ = (id) => document.getElementById(id);

    let requestInProgress = false;
    let refreshTimer = null;
    let analysisEnabled = false;

    // =====================================================
    // UTILITÁRIOS
    // =====================================================

    function setText(id, value) {
        const element = $(id);
        if (!element) return;

        element.textContent =
            value === null || value === undefined || value === ""
                ? "—"
                : String(value);
    }

    function formatDate(value) {
        if (!value) return "Ainda não realizada";

        const date = new Date(value);
        if (Number.isNaN(date.getTime())) return String(value);

        return date.toLocaleString("pt-BR");
    }

    function formatNumber(value, digits = 2) {
        const number = Number(value);

        if (!Number.isFinite(number)) return "—";

        return number.toLocaleString("pt-BR", {
            minimumFractionDigits: digits,
            maximumFractionDigits: digits
        });
    }

    function formatPercent(value) {
        const number = Number(value);

        if (!Number.isFinite(number)) return "—";

        const percent =
            number > 0 && number <= 1 ? number * 100 : number;

        return `${formatNumber(percent)}%`;
    }

    function showMessage(id, message, type = "info") {
        let element = $(id);

        if (!element) {
            const anchor =
                id === "config-message"
                    ? $("config-form")
                    : id === "key-results"
                        ? $("test-all-keys")
                        : $("start-analysis");

            if (!anchor) return;

            element = document.createElement("div");
            element.id = id;
            element.className = "mb-3 rounded-lg border p-3 text-xs";

            anchor.parentNode.insertBefore(
                element,
                anchor.nextSibling
            );
        }

        element.textContent = message || "";

        element.classList.remove(
            "hidden",
            "bg-rose-500/10",
            "border-rose-500/20",
            "text-rose-400",
            "bg-emerald-500/10",
            "border-emerald-500/20",
            "text-emerald-400",
            "bg-amber-500/10",
            "border-amber-500/20",
            "text-amber-400",
            "bg-sky-500/10",
            "border-sky-500/20",
            "text-sky-400"
        );

        if (!message) {
            element.classList.add("hidden");
            return;
        }

        const styles = {
            error: [
                "bg-rose-500/10",
                "border-rose-500/20",
                "text-rose-400"
            ],
            success: [
                "bg-emerald-500/10",
                "border-emerald-500/20",
                "text-emerald-400"
            ],
            warning: [
                "bg-amber-500/10",
                "border-amber-500/20",
                "text-amber-400"
            ],
            info: [
                "bg-sky-500/10",
                "border-sky-500/20",
                "text-sky-400"
            ]
        };

        element.classList.add(...(styles[type] || styles.info));
    }

    function setLoading(button, loading, message = "Aguarde...") {
        if (!button) return;

        if (loading) {
            if (!button.dataset.originalText) {
                button.dataset.originalText = button.textContent;
            }

            button.disabled = true;
            button.textContent = message;
        } else {
            button.disabled = false;

            if (button.dataset.originalText) {
                button.textContent = button.dataset.originalText;
                delete button.dataset.originalText;
            }
        }
    }

    function csrfToken() {
        const meta = document.querySelector(
            'meta[name="csrf-token"]'
        );

        if (meta) return meta.content;

        const input = document.querySelector(
            'input[name="csrf_token"]'
        );

        return input ? input.value : "";
    }

    // =====================================================
    // COMUNICAÇÃO COM O FLASK
    // =====================================================

    async function api(url, options = {}) {
        const method = (options.method || "GET").toUpperCase();
        const headers = new Headers(options.headers || {});

        headers.set("Accept", "application/json");

        if (method !== "GET" && method !== "HEAD") {
            const token = csrfToken();

            if (token) {
                headers.set("X-CSRFToken", token);
            }

            if (options.body !== undefined) {
                headers.set("Content-Type", "application/json");
            }
        }

        const response = await fetch(url, {
            ...options,
            method,
            headers,
            credentials: "same-origin",
            cache: "no-store"
        });

        const contentType =
            response.headers.get("content-type") || "";

        let data;

        if (contentType.includes("application/json")) {
            data = await response.json();
        } else {
            const responseText = await response.text();

            data = { message: responseText };
        }

        if (!response.ok || data.success === false) {
            if (response.status === 401) {
                throw new Error(
                    "Sessão expirada. Entre novamente no sistema."
                );
            }

            if (response.status === 403) {
                throw new Error(
                    "Acesso negado. Verifique as permissões da conta."
                );
            }

            throw new Error(
                data.error ||
                data.message ||
                `Erro HTTP ${response.status}`
            );
        }

        return data;
    }

    // =====================================================
    // CONFIGURAÇÕES
    // =====================================================

    function getConfigFromForm() {
        return {
            timeframe: $("timeframe")?.value || "5min",
            window_candles: Number(
                $("window_candles")?.value || 24
            ),
            leaders: Number($("leaders")?.value || 4),
            followers_per_leader: Number(
                $("followers_per_leader")?.value || 6
            ),
            min_similarity: Number(
                $("min_similarity")?.value || 70
            ),
            update_seconds: Number(
                $("update_seconds")?.value || 240
            ),
            closed_candles_only:
                $("closed_candles_only")?.checked ?? true,
            automatic_pairs:
                $("automatic_pairs")?.checked ?? true
        };
    }

    const CONFIG_DEFAULTS = {
        timeframe: "5min",
        window_candles: 24,
        leaders: 4,
        followers_per_leader: 6,
        min_similarity: 70,
        update_seconds: 240
    };

    function configValueOrDefault(value, fallback) {
        if (value === null || value === undefined) return fallback;
        if (typeof value === "string" && value.trim() === "") return fallback;
        if (typeof fallback === "number" && !Number.isFinite(Number(value))) {
            return fallback;
        }
        return value;
    }

    function fillConfigForm(config = {}) {
        config = config || {};
        const fields = {};

        for (const [id, fallback] of Object.entries(CONFIG_DEFAULTS)) {
            fields[id] = configValueOrDefault(config[id], fallback);
        }

        for (const [id, value] of Object.entries(fields)) {
            if ($(id)) $(id).value = value;
        }

        if ($("closed_candles_only")) {
            $("closed_candles_only").checked =
                config.closed_candles_only ?? true;
        }

        if ($("automatic_pairs")) {
            $("automatic_pairs").checked =
                config.automatic_pairs ?? true;
        }
    }

    let tutorialStateInitialized = false;

    function updateKeyStatuses(config = {}) {
        const keys = config.api_keys || [];
        let configuredCount = 0;

        for (let number = 1; number <= 4; number++) {
            let isConfigured = false;

            if (Array.isArray(keys)) {
                const entry = keys.find((item) => Number(item?.number) === number);
                isConfigured = Boolean(entry?.configured);
            } else if (keys && typeof keys === "object") {
                isConfigured = Boolean(keys[`api_key_${number}`] || keys[number]);
            }

            const input = $(`api-key-${number}`);
            const statusSpan = $(`key-status-${number}`);

            if (isConfigured) {
                configuredCount++;
                if (input && (!input.value || input.value === "")) {
                    input.value = "••••••••••••••••";
                }
                if (statusSpan && statusSpan.textContent !== "Conectada ✓" && statusSpan.textContent !== "Falhou ✗") {
                    statusSpan.textContent = "Configurada ✓";
                    statusSpan.className = "text-[11px] text-emerald-300 font-semibold";
                }
            }
        }

        updateKeysCard(configuredCount);

        // Tutorial da chave: aberto para quem ainda não tem chave,
        // recolhido para quem já tem. Só no primeiro carregamento,
        // para não fechar/abrir sozinho enquanto a pessoa lê.
        if (!tutorialStateInitialized) {
            tutorialStateInitialized = true;
            const tutorial = $("api-key-tutorial");
            if (tutorial) {
                tutorial.open = configuredCount === 0;
            }
        }
    }

    async function loadConfig() {
        try {
            const response = await api("/api/config");

            const config =
                response.config ||
                response.settings ||
                response;

            fillConfigForm(config);
            updateMetrics(config, response);
            updateKeyStatuses(config);

            return config;
        } catch (error) {
            showMessage(
                "config-message",
                `Erro ao carregar configurações: ${error.message}`,
                "error"
            );

            return null;
        }
    }

    async function saveConfig(event) {
        if (event) event.preventDefault();

        const button = $("save-config");

        setLoading(button, true, "Salvando...");

        try {
            const response = await api("/api/config", {
                method: "POST",
                body: JSON.stringify(getConfigFromForm())
            });

            showMessage(
                "config-message",
                response.message || "Configurações salvas com sucesso!",
                "success"
            );

            await loadConfig();
            await refreshState();
        } catch (error) {
            showMessage(
                "config-message",
                `Falha ao salvar: ${error.message}`,
                "error"
            );
        } finally {
            setLoading(button, false);
        }
    }

    // =====================================================
    // MÉTRICAS
    // =====================================================

    function getConfiguredKeysCount(config = {}, state = {}) {
        if (Number.isFinite(Number(config.api_keys_count))) {
            return Number(config.api_keys_count);
        }

        if (Number.isFinite(Number(state.api_keys_count))) {
            return Number(state.api_keys_count);
        }

        const keys = config.api_keys || config.keys || [];

        if (Array.isArray(keys)) {
            return keys.filter((item) => {
                if (typeof item === "boolean") return item;

                return Boolean(
                    item &&
                    (
                        item.configured === true ||
                        item.has_key === true ||
                        item.saved === true ||
                        item.status === "configured" ||
                        item.status === "ok"
                    )
                );
            }).length;
        }

        return 0;
    }

    function updateKeysCard(count) {
        const safeCount = Math.max(0, Math.min(4, Number(count) || 0));
        setText("metric-keys", `${safeCount} / 4`);
    }

    function updateMetrics(config = {}, state = {}) {
        setText("metric-leaders", configValueOrDefault(config.leaders, 4));

        setText(
            "metric-followers",
            configValueOrDefault(config.followers_per_leader, 6)
        );

        setText(
            "metric-similarity",
`${configValueOrDefault(config.min_similarity, 70)}%`
        );

        const count = getConfiguredKeysCount(config, state);

        updateKeysCard(count);
    }

    // =====================================================
    // CHAVES DE API
    // =====================================================

    async function saveKey(number) {
        const input = $(`api-key-${number}`);
        const button = document.querySelector(
            `[data-save-key="${number}"]`
        );

        const key = input?.value.trim() || "";

        if (!key || key === "••••••••••••••••") {
            showMessage(
                "key-results",
                `Digite uma nova chave da API ${number} antes de salvar.`,
                "warning"
            );
            return;
        }

        setLoading(button, true, "Salvando...");

        try {
            const response = await api(`/api/keys/${number}`, {
                method: "POST",
                body: JSON.stringify({ api_key: key })
            });

            showMessage(
                "key-results",
                response.message || `Chave ${number} salva com sucesso!`,
                "success"
            );

            await loadConfig();
            await refreshState();
        } catch (error) {
            showMessage(
                "key-results",
                `Erro ao salvar a chave ${number}: ${error.message}`,
                "error"
            );
        } finally {
            setLoading(button, false);
        }
    }

    async function testKey(number) {
        const input = $(`api-key-${number}`);
        const button = document.querySelector(`[data-test-key="${number}"]`);
        const statusSpan = $(`key-status-${number}`);

        const key = input?.value.trim() || "";

        if (statusSpan) {
            statusSpan.textContent = "A testar...";
            statusSpan.className = "text-[11px] text-sky-300 font-semibold";
        }

        setLoading(button, true, "Testando...");

        try {
            const response = await api(`/api/keys/test/${number}`, {
                method: "POST",
                body: JSON.stringify({ api_key: key })
            });

            if (response.success && response.test_success) {
                if (statusSpan) {
                    statusSpan.textContent = "Conectada ✓";
                    statusSpan.className = "text-[11px] text-emerald-300 font-semibold";
                }
                showMessage(
                    "key-results",
                    `API ${number}: Conexão com a Twelve Data confirmada com sucesso.`,
                    "success"
                );
            } else {
                if (statusSpan) {
                    statusSpan.textContent = "Falhou ✗";
                    statusSpan.className = "text-[11px] text-rose-300 font-semibold";
                }
                showMessage(
                    "key-results",
                    `API ${number}: ${response.message || "Falha ao validar chave."}`,
                    "error"
                );
            }

            await loadConfig();
            await refreshState();
        } catch (error) {
            if (statusSpan) {
                statusSpan.textContent = "Falhou ✗";
                statusSpan.className = "text-[11px] text-rose-300 font-semibold";
            }
            showMessage(
                "key-results",
                `Erro ao testar a chave ${number}: ${error.message}`,
                "error"
            );
        } finally {
            setLoading(button, false);
        }
    }

    async function testAllKeys() {
        const button = $("test-all-keys");

        setLoading(button, true, "Testando...");

        try {
            const response = await api("/api/keys/test-all", {
                method: "POST",
                body: JSON.stringify({})
            });

            const results = response.results;

            let message = response.message || "Teste concluído.";

            if (Array.isArray(results) && results.length > 0) {
                message += "\n" + results.map((item) => {
                    if (typeof item === "string") return item;

                    const number =
                        item.number ??
                        item.key_number ??
                        item.id ??
                        "";

                    const status =
                        item.message ??
                        item.status ??
                        item.error ??
                        "Resultado recebido";

                    return `API ${number}: ${status}`;
                }).join("\n");
            }

            showMessage(
                "key-results",
                message,
                response.success === false ? "warning" : "success"
            );

            await loadConfig();
            await refreshState();
        } catch (error) {
            showMessage(
                "key-results",
                `Erro ao testar as chaves: ${error.message}`,
                "error"
            );
        } finally {
            setLoading(button, false);
        }
    }

    // =====================================================
    // CONTROLE DA ANÁLISE
    // =====================================================

    function setAnalysisStatus(enabled) {
        analysisEnabled = Boolean(enabled);

        setText(
            "statusText",
            analysisEnabled ? "Ligada" : "Desligada"
        );

        setText(
            "system-analysis-status",
            analysisEnabled
                ? "Análise ativada"
                : "Análise desativada"
        );

        const dot = $("statusDot");

        if (dot) {
            dot.classList.remove(
                "bg-slate-500",
                "bg-emerald-400",
                "bg-rose-500"
            );

            dot.classList.add(
                analysisEnabled ? "bg-emerald-400" : "bg-slate-500"
            );
        }

        const startButton = $("start-analysis");
        const stopButton = $("stop-analysis");

        // Cor e texto refletem o estado atual: o botão destacado
        // mostra o estado (ligada = "LIGADO" verde; desligada =
        // "DESLIGADO" vermelho) e o outro, apagado/neutro e
        // clicável, mostra a ação ("PARAR" / "INICIAR").
        const stateClasses = [
            "bg-sky-600", "hover:bg-sky-500",
            "bg-emerald-600", "hover:bg-emerald-500",
            "bg-rose-600", "hover:bg-rose-500", "bg-rose-600/30",
            "bg-slate-700/60", "hover:bg-slate-600",
            "text-white", "text-slate-300", "text-slate-400",
            "shadow-lg", "shadow-emerald-600/30", "shadow-rose-600/30",
            "ring-1", "ring-emerald-400/60", "ring-rose-400/60",
            "opacity-50", "cursor-not-allowed", "cursor-pointer"
        ];

        const neutralClasses = [
            "bg-slate-700/60", "hover:bg-slate-600",
            "text-slate-300", "cursor-pointer"
        ];

        function applyButtonState(button, highlighted, activeClasses) {
            if (!button) return;

            button.classList.remove(...stateClasses);
            button.classList.add(
                ...(highlighted ? activeClasses : neutralClasses)
            );
            button.setAttribute("aria-pressed", String(highlighted));
        }

        if (startButton) {
            startButton.textContent = analysisEnabled ? "LIGADO" : "INICIAR";
            startButton.disabled = analysisEnabled;
            applyButtonState(startButton, analysisEnabled, [
                "bg-emerald-600", "hover:bg-emerald-500",
                "text-white", "shadow-lg", "shadow-emerald-600/30",
                "ring-1", "ring-emerald-400/60", "cursor-not-allowed"
            ]);
        }

        if (stopButton) {
            stopButton.textContent = analysisEnabled ? "PARAR" : "DESLIGADO";
            stopButton.disabled = !analysisEnabled;
            applyButtonState(stopButton, !analysisEnabled, [
                "bg-rose-600", "hover:bg-rose-500",
                "text-white", "shadow-lg", "shadow-rose-600/30",
                "ring-1", "ring-rose-400/60", "cursor-not-allowed"
            ]);
        }
    }

    async function changeAnalysisState(desiredEnabled) {
        if (requestInProgress) return;

        if (analysisEnabled === Boolean(desiredEnabled)) {
            showMessage(
                "analysis-message",
                desiredEnabled
                    ? "A análise já está ativada."
                    : "A análise já está desativada.",
                "info"
            );
            return;
        }

        const button = desiredEnabled
            ? $("start-analysis")
            : $("stop-analysis");

        // Reflete o novo estado na hora; se a chamada falhar,
        // o refreshState do finally restaura o estado real.
        setAnalysisStatus(desiredEnabled);

        setLoading(
            button,
            true,
            desiredEnabled ? "Iniciando..." : "Parando..."
        );

        try {
            const response = await api("/api/toggle", {
                method: "POST",
                body: JSON.stringify({
                    enabled: Boolean(desiredEnabled)
                })
            });

            showMessage(
                "analysis-message",
                response.message ||
                    "Solicitação enviada. Atualizando estado...",
                "success"
            );

            await refreshState();
        } catch (error) {
            showMessage(
                "analysis-message",
                `Não foi possível alterar a análise: ${error.message}`,
                "error"
            );
        } finally {
            setLoading(button, false);
            // Reaplica texto/cor/disabled do estado (o setLoading
            // restaura o texto antigo e reabilita o botão).
            setAnalysisStatus(analysisEnabled);
            await refreshState();
        }
    }

    // =====================================================
    // RESULTADOS
    // =====================================================

    function parseResults(value) {
        if (!value) return {};

        if (typeof value === "string") {
            try {
                return JSON.parse(value);
            } catch {
                return {};
            }
        }

        return value;
    }

    function getLeaders(results) {
        results = parseResults(results);

        if (Array.isArray(results)) return results;
        if (Array.isArray(results.leaders)) return results.leaders;
        if (Array.isArray(results.results)) return results.results;
        if (Array.isArray(results.data)) return results.data;
        if (Array.isArray(results.items)) return results.items;

        return [];
    }

    function getFirst(object, names, fallback = null) {
        for (const name of names) {
            if (
                object &&
                object[name] !== undefined &&
                object[name] !== null &&
                object[name] !== ""
            ) {
                return object[name];
            }
        }

        return fallback;
    }

    function createElement(tag, className, text) {
        const element = document.createElement(tag);

        if (className) element.className = className;

        if (text !== null && text !== undefined) {
            element.textContent = String(text);
        }

        return element;
    }

    function formatSignedPercent(value) {
        const number = Number(value);
        if (!Number.isFinite(number)) return "—";
        return `${number >= 0 ? "+" : ""}${number.toFixed(2)}%`;
    }

    function directionInfo(item) {
        const code = String(item?.direction_code || "").toUpperCase();
        const direction = String(item?.direction || "").toUpperCase();
        const icon = String(item?.direction_icon || "");
        const ret = Number(item?.return_pct);

        if (
            code === "UP" || code === "BUY" || code === "ALTA" ||
            direction.includes("ALTA") || direction.includes("BUY") ||
            icon.includes("▲") || icon.includes("⬆")
        ) {
            return { arrow: "▲", className: "text-emerald-400" };
        }

        if (
            code === "DOWN" || code === "SELL" || code === "BAIXA" ||
            direction.includes("BAIXA") || direction.includes("SELL") ||
            icon.includes("▼") || icon.includes("⬇")
        ) {
            return { arrow: "▼", className: "text-rose-400" };
        }

        if (Number.isFinite(ret) && ret > 0) {
            return { arrow: "▲", className: "text-emerald-400" };
        }

        if (Number.isFinite(ret) && ret < 0) {
            return { arrow: "▼", className: "text-rose-400" };
        }

        return { arrow: "▲", className: "text-emerald-400" };
    }

    function metricBlock(label, value, valueClass = "text-slate-100") {
        const block = createElement("div", "");
        block.appendChild(createElement(
            "div",
            "mb-0.5 text-[11px] font-semibold uppercase leading-snug tracking-normal text-slate-300",
            label
        ));
        block.appendChild(createElement(
            "div",
            `text-[13px] font-semibold leading-snug ${valueClass}`,
            value
        ));
        return block;
    }

    function updateSystemInfo(state, config, results) {
        const pairsAnalyzed =
            state.pairs_count ??
            results?.symbols_analyzed ??
            (Array.isArray(state.current_batch)
                ? state.current_batch.length
                : null);

        setText("sys-status", state.status || "—");
        setText(
            "sys-pairs",
            pairsAnalyzed === null || pairsAnalyzed === undefined
                ? "—"
                : pairsAnalyzed
        );
        setText(
            "sys-timeframe",
            configValueOrDefault(config?.timeframe, "5min")
        );
        setText(
            "sys-window",
            configValueOrDefault(config?.window_candles, 24)
        );
        setText(
            "sys-similarity",
            `${configValueOrDefault(config?.min_similarity, 70)}%`
        );
    }

    function renderResults(state) {
        const container = $("results-area");
        if (!container) return;

        const results = parseResults(
            state.last_results_json ??
            state.last_results ??
            state.results ??
            null
        );

        const leaders = getLeaders(results);
        const config = state.config || state.settings || {};

        updateSystemInfo(state, config, results);

        setText(
            "results-count",
            `${leaders.length} resultado${leaders.length === 1 ? "" : "s"}`
        );

        container.replaceChildren();

        if (leaders.length === 0) {
            const message = state.analysis_enabled
                ? "Análise ativada. Aguardando resultados do analisador."
                : "Nenhum resultado disponível. Configure as APIs e inicie a análise.";

            container.appendChild(
                createElement(
                    "div",
                    "col-span-full rounded-lg border border-slate-800 bg-slate-900/70 p-4 text-sm leading-normal text-slate-300",
                    message
                )
            );

            return;
        }

        leaders.forEach((leader, index) => {
            if (!leader || typeof leader !== "object") {
                leader = { symbol: String(leader) };
            }

            const symbol = getFirst(
                leader,
                ["symbol", "pair", "ticker", "name", "asset"],
                `Líder ${index + 1}`
            );

            const followersRaw = getFirst(
                leader,
                ["followers", "related_markets", "similar_markets", "children"],
                []
            );
            const followers = Array.isArray(followersRaw) ? followersRaw : [];
            const direction = directionInfo(leader);
            const returnPct = Number(leader.return_pct);
            const returnClass = Number.isFinite(returnPct) && returnPct < 0
                ? "text-rose-400"
                : "text-emerald-400";

            const card = createElement(
                "article",
                "rounded-lg border border-slate-800 bg-slate-900/70 p-3 text-xs"
            );

            const header = createElement(
                "div",
                "mb-3 flex items-center justify-between"
            );
            header.appendChild(createElement(
                "h3",
                "text-sm font-bold text-white",
                symbol
            ));
            header.appendChild(createElement(
                "span",
                `text-sm ${direction.className}`,
                direction.arrow
            ));
            card.appendChild(header);

            const metrics = createElement(
                "div",
                "mb-3 grid grid-cols-3 gap-x-2 gap-y-3 border-b border-slate-800 pb-3"
            );
            metrics.appendChild(metricBlock(
                "Movimento",
                formatSignedPercent(leader.return_pct),
                returnClass
            ));
            metrics.appendChild(metricBlock(
                "Score",
                formatNumber(getFirst(leader, ["score", "leader_score"], null), 1)
            ));
            metrics.appendChild(metricBlock(
                "Força",
                formatNumber(leader.strength, 1)
            ));
            metrics.appendChild(metricBlock(
                "Início",
                formatNumber(leader.onset, 1)
            ));
            metrics.appendChild(metricBlock(
                "Força inicial",
                formatNumber(leader.early_strength, 1)
            ));
            metrics.appendChild(metricBlock(
                "Seguidores",
                followers.length
            ));
            card.appendChild(metrics);

            card.appendChild(createElement(
                "p",
                "mb-2 text-[11px] font-semibold uppercase leading-snug tracking-normal text-slate-300",
                "Seguidores"
            ));

            if (followers.length === 0) {
                card.appendChild(createElement(
                    "p",
                    "py-2 text-center text-xs leading-normal text-slate-400",
                    "Nenhum seguidor acima da similaridade mínima."
                ));
            } else {
                followers.forEach((follower) => {
                    const item = (follower && typeof follower === "object")
                        ? follower
                        : { symbol: follower };
                    const followerName = getFirst(
                        item,
                        ["symbol", "pair", "ticker", "name", "asset"],
                        "Ativo"
                    );
                    const followerDirection = directionInfo(item);
                    const followerReturn = Number(item.return_pct);
                    const followerReturnClass =
                        Number.isFinite(followerReturn) && followerReturn < 0
                            ? "text-rose-400"
                            : "text-emerald-400";

                    const row = createElement(
                        "div",
                        "flex items-center justify-between gap-2 py-1"
                    );
                    const left = createElement(
                        "span",
                        "flex items-center gap-2 font-semibold text-slate-200"
                    );
                    left.appendChild(createElement(
                        "span",
                        followerDirection.className,
                        followerDirection.arrow
                    ));
                    left.appendChild(createElement("span", "", followerName));
                    row.appendChild(left);

                    const right = createElement(
                        "span",
                        "flex items-start gap-3"
                    );
                    right.appendChild(metricBlock(
                        "MOVIMENTO",
                        formatSignedPercent(item.return_pct),
                        followerReturnClass
                    ));
                    if (item.similarity !== undefined && item.similarity !== null) {
                        right.appendChild(metricBlock(
                            "SIMILARIDADE",
                            `${formatNumber(item.similarity, 1)}%`,
                            "text-slate-200"
                        ));
                    }
                    row.appendChild(right);
                    card.appendChild(row);
                });
            }

            container.appendChild(card);
        });
    }

    // =====================================================
    // ATUALIZAÇÃO DO ESTADO
    // =====================================================

    async function refreshState() {
        if (requestInProgress) return null;

        requestInProgress = true;

        try {
            const state = await api("/api/state");
            const config = state.config || state.settings || {};

            setAnalysisStatus(
                state.analysis_enabled ??
                state.enabled ??
                state.is_running ??
                false
            );

            const lastAnalysis =
                state.last_analysis_at ||
                state.last_update ||
                state.updated_at ||
                null;

            setText("lastUpdate", formatDate(lastAnalysis));
            setText(
                "nextUpdate",
                state.analysis_enabled
                    ? formatDate(state.next_analysis_at || state.next_update)
                    : "—"
            );
            if (state.status) {
                setText("system-analysis-status", state.status);
            }

            const error =
                state.last_analysis_error ||
                state.analysis_error ||
                "";

            if (error) {
                showMessage("analysis-error", error, "error");
            } else {
                showMessage("analysis-error", "", "info");
            }

            updateMetrics(config, state);
            updateKeyStatuses(config);
            renderResults(state);

            return state;
        } catch (error) {
            showMessage(
                "analysis-error",
                `Falha ao atualizar o painel: ${error.message}`,
                "error"
            );

            setText(
                "system-analysis-status",
                "Sem comunicação com o servidor"
            );

            return null;
        } finally {
            requestInProgress = false;
        }
    }

    // =====================================================
    // EVENTOS
    // =====================================================

    $("config-form")?.addEventListener("submit", saveConfig);

    $("start-analysis")?.addEventListener("click", () => {
        changeAnalysisState(true);
    });

    $("stop-analysis")?.addEventListener("click", () => {
        changeAnalysisState(false);
    });

    $("test-all-keys")?.addEventListener("click", testAllKeys);

    for (let number = 1; number <= 4; number++) {
        document
            .querySelector(`[data-save-key="${number}"]`)
            ?.addEventListener("click", () => saveKey(number));

        document
            .querySelector(`[data-test-key="${number}"]`)
            ?.addEventListener("click", () => testKey(number));
    }

    $("refresh-state")?.addEventListener("click", async () => {
        const button = $("refresh-state");

        setLoading(button, true, "Atualizando...");

        try {
            await loadConfig();
            await refreshState();
        } finally {
            setLoading(button, false);
        }
    });

    // =====================================================
    // INICIALIZAÇÃO
    // =====================================================

    async function initializeDashboard() {
        fillConfigForm({});
        await loadConfig();
        await refreshState();

        if (refreshTimer) {
            window.clearInterval(refreshTimer);
        }

        refreshTimer = window.setInterval(async () => {
            await refreshState();
        }, 10000);
    }

    initializeDashboard();
});