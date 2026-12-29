/* Three Health — chat clínico ("Pergunte ao prontuário").
 *
 * O profissional pergunta sobre o paciente; a pergunta vai para
 * /pacientes/<id>/perguntar com as últimas trocas da conversa, e a resposta
 * volta com os códigos das fontes ([L1] laudo, [T1] tratamento, [E1] evolução,
 * [P] programa). Cada código vira uma etiqueta com o rótulo da fonte, e a lista
 * das fontes citadas fica embaixo da resposta.
 *
 * A conversa vive só nesta tela: nada é gravado, e "Limpar conversa" apaga.
 * O texto da IA entra sempre como texto (textContent), nunca como HTML.
 */
(function () {
    'use strict';

    const CITACAO = /\[((?:L|T|E)\d{1,2}|P)\]/g;
    const TURNOS_ENVIADOS = 4;

    // "a dor caiu [E1] [E4]" → [{texto: "a dor caiu "}, {codigo: "E1", rotulo}, {texto: " "}, {codigo: "E4", rotulo}]
    function partes(texto, fontes) {
        const rotulos = {};
        (fontes || []).forEach(f => { rotulos[f.codigo] = f.rotulo; });
        const saida = [];
        let ultimo = 0;
        texto.replace(CITACAO, (trecho, codigo, pos) => {
            if (pos > ultimo) saida.push({ texto: texto.slice(ultimo, pos) });
            saida.push(rotulos[codigo] ? { codigo, rotulo: rotulos[codigo] } : { texto: trecho });
            ultimo = pos + trecho.length;
            return trecho;
        });
        if (ultimo < texto.length) saida.push({ texto: texto.slice(ultimo) });
        return saida;
    }

    function init(root, fetchFn, doc) {
        const log = root.querySelector('[data-chat-log]');
        const form = root.querySelector('[data-chat-form]');
        const input = root.querySelector('[data-chat-input]');
        const send = root.querySelector('[data-chat-send]');
        const clear = root.querySelector('[data-chat-clear]');
        const status = root.querySelector('[data-chat-status]');
        const sugestoes = root.querySelector('[data-chat-suggestions]');
        const url = root.dataset.chatUrl;
        let historico = [];
        let ocupado = false;

        function el(tag, classe, texto) {
            const node = doc.createElement(tag);
            if (classe) node.className = classe;
            if (texto !== undefined) node.textContent = texto;
            return node;
        }

        function setStatus(texto, erro) {
            status.textContent = texto || '';
            status.classList.toggle('is-error', Boolean(erro));
        }

        function mostrarPergunta(pergunta) {
            const msg = el('div', 'chat-msg chat-msg-pergunta');
            msg.appendChild(el('div', 'chat-msg-texto', pergunta));
            log.appendChild(msg);
        }

        function mostrarResposta(resposta, fontes) {
            const msg = el('div', 'chat-msg chat-msg-resposta');
            const corpo = el('div', 'chat-msg-texto');
            partes(resposta, fontes).forEach(p => {
                if (p.codigo) {
                    const cite = el('span', 'chat-cite', p.codigo);
                    cite.title = p.rotulo;
                    corpo.appendChild(cite);
                } else {
                    corpo.appendChild(doc.createTextNode(p.texto));
                }
            });
            msg.appendChild(corpo);
            if (fontes && fontes.length) {
                const lista = el('div', 'chat-sources');
                lista.appendChild(el('span', 'chat-sources-label', 'Fontes:'));
                fontes.forEach(f => {
                    const item = el('span', 'chat-source');
                    item.appendChild(el('b', '', f.codigo));
                    item.appendChild(doc.createTextNode(' ' + f.rotulo));
                    lista.appendChild(item);
                });
                msg.appendChild(lista);
            }
            log.appendChild(msg);
            if (msg.scrollIntoView) msg.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
        }

        async function perguntar(pergunta) {
            pergunta = (pergunta || '').trim();
            if (ocupado) return;
            if (pergunta.length < 3) {
                setStatus('Escreva a sua pergunta sobre o paciente.', true);
                input.focus();
                return;
            }
            ocupado = true;
            send.disabled = true;
            mostrarPergunta(pergunta);
            input.value = '';
            if (sugestoes) sugestoes.hidden = true;
            setStatus('Consultando o prontuário…');
            try {
                const response = await fetchFn(url, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
                    body: JSON.stringify({ pergunta, historico: historico.slice(-TURNOS_ENVIADOS) }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok || !data.resposta) {
                    setStatus(data.error || 'Não foi possível responder agora. Tente de novo em instantes.', true);
                    input.value = pergunta;
                    log.removeChild(log.lastChild);
                    return;
                }
                mostrarResposta(data.resposta, data.fontes || []);
                historico.push({ pergunta, resposta: data.resposta });
                clear.hidden = false;
                setStatus('');
            } catch (e) {
                setStatus('Sem conexão. Tente de novo.', true);
                input.value = pergunta;
                log.removeChild(log.lastChild);
            } finally {
                ocupado = false;
                send.disabled = false;
            }
        }

        form.addEventListener('submit', event => {
            if (event && event.preventDefault) event.preventDefault();
            return perguntar(input.value);
        });
        input.addEventListener('keydown', event => {
            if (event.key === 'Enter' && !event.shiftKey && !event.isComposing) {
                event.preventDefault();
                perguntar(input.value);
            }
        });
        root.querySelectorAll('[data-chat-suggestion]').forEach(botao => {
            botao.addEventListener('click', () => perguntar(botao.textContent));
        });
        clear.addEventListener('click', () => {
            historico = [];
            while (log.firstChild) log.removeChild(log.firstChild);
            clear.hidden = true;
            if (sugestoes) sugestoes.hidden = false;
            setStatus('');
            input.focus();
        });

        return { perguntar, getHistorico: () => historico };
    }

    function boot() {
        document.querySelectorAll('[data-clinical-chat]').forEach(root => init(root, window.fetch.bind(window), document));
    }

    if (typeof window !== 'undefined') window.ThreeHealthClinicalChat = { init, partes };
    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
        else boot();
    }
})();
