// Harness do chat clínico (static/chat-clinico.js) com DOM mínimo e fetch falso.
// Uso: node chat_harness.js <script> <cenario>   (cenários: ok, erro, limpar, html)
'use strict';

function node(tag) {
    const listeners = {};
    const classes = new Set();
    const n = {
        tag, className: '', title: '', hidden: false, value: '', disabled: false, dataset: {}, children: [], _text: '',
        classList: { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: c => classes.has(c) },
        addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
        fire: async (ev, arg) => { for (const fn of listeners[ev] || []) await fn(arg || { preventDefault() {} }); },
        focus() {},
        appendChild(child) { n.children.push(child); return child; },
        removeChild(child) { n.children.splice(n.children.indexOf(child), 1); return child; },
        get firstChild() { return n.children[0] || null; },
        get lastChild() { return n.children[n.children.length - 1] || null; },
        get textContent() { return tag === '#text' ? n._text : n._text + n.children.map(c => c.textContent).join(''); },
        set textContent(v) { n._text = String(v); n.children = []; },
    };
    return n;
}

const doc = {
    createElement: tag => node(tag),
    createTextNode: text => { const t = node('#text'); t._text = text; return t; },
};

const [script, cenario] = process.argv.slice(2);
const sugestao = node('button');
sugestao.textContent = 'Como está a dor?';
const els = {
    '[data-chat-log]': node('div'),
    '[data-chat-form]': node('form'),
    '[data-chat-input]': node('textarea'),
    '[data-chat-send]': node('button'),
    '[data-chat-clear]': Object.assign(node('button'), { hidden: true }),
    '[data-chat-status]': node('p'),
    '[data-chat-suggestions]': node('div'),
};
const root = {
    dataset: { chatUrl: '/pacientes/pac-a/perguntar' },
    querySelector: sel => els[sel] || null,
    querySelectorAll: sel => (sel === '[data-chat-suggestion]' ? [sugestao] : []),
};

const chamadas = [];
async function fakeFetch(url, opts) {
    chamadas.push({ url, body: JSON.parse(opts.body) });
    if (cenario === 'erro') return { ok: false, json: async () => ({ error: 'Limite de gasto diário atingido.' }) };
    if (cenario === 'html') return { ok: true, json: async () => ({ resposta: '<img src=x onerror="alert(1)"> [L1]', fontes: [] }) };
    return {
        ok: true,
        json: async () => ({
            resposta: 'Caiu de 7 para 3 [E1] [E2].',
            fontes: [{ codigo: 'E1', rotulo: 'Evolução · 10/10/2026' }, { codigo: 'E2', rotulo: 'Evolução · 01/12/2026' }],
        }),
    };
}

global.window = {};
require(script);
const chat = window.ThreeHealthClinicalChat.init(root, fakeFetch, doc);
(async () => {
    await sugestao.fire('click');  // primeira pergunta pela sugestão
    if (cenario === 'ok') {
        els['[data-chat-input]'].value = 'E a função?';
        await els['[data-chat-form]'].fire('submit');
    }
    if (cenario === 'limpar') await els['[data-chat-clear]'].fire('click');

    const log = els['[data-chat-log]'].children;
    const resposta = log[1];
    const corpo = resposta ? resposta.children[0] : null;
    const lista = resposta ? resposta.children[1] : null;
    process.stdout.write(JSON.stringify({
        chamadas,
        mensagens: log.map(m => ({ classe: m.className, texto: m.textContent })),
        textoResposta: corpo ? corpo.textContent : null,
        citacoes: corpo ? corpo.children.filter(c => c.className === 'chat-cite').map(c => [c.textContent, c.title]) : [],
        fontes: lista ? lista.children.filter(c => c.className === 'chat-source').map(c => c.textContent) : [],
        historico: chat.getHistorico(),
        status: els['[data-chat-status]'].textContent,
        erro: els['[data-chat-status]'].classList.contains('is-error'),
        campo: els['[data-chat-input]'].value,
        sugestoesEscondidas: els['[data-chat-suggestions]'].hidden,
        limparVisivel: !els['[data-chat-clear]'].hidden,
    }));
})();
