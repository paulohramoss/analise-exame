// Harness do "Organizar com IA" (static/evolucao-escriba.js) com DOM mínimo e fetch falso.
// Uso: node escriba_harness.js <script> <cenario>
'use strict';

function element(extra) {
    const listeners = {};
    const classes = new Set();
    return Object.assign({
        hidden: false, textContent: '', value: '', disabled: false, dataset: {},
        classList: { toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: c => classes.has(c) },
        addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
        fire: async ev => { for (const fn of listeners[ev] || []) await fn(); },
        focus() {},
    }, extra || {});
}

const [script, cenario] = process.argv.slice(2);
const ditado = cenario === 'curto' ? 'dor 3' : 'paciente relata dor 3 ao subir escada, fez agachamento sem dor, segue progressão';
const els = {
    '[data-organize]': element({ dataset: { organizeUrl: '/pacientes/pac-a/evolucoes/organizar' } }),
    '[data-organize-undo]': element({ hidden: true }),
    '[data-organize-status]': element(),
    '[data-dictation-field]': element({ value: ditado }),
    'input[name="dor_eva"]': element({ value: cenario === 'dor_preenchida' ? '5' : '' }),
    'input[name="funcao"]': element(),
};
const root = { querySelector: sel => els[sel] || null };
const chamadas = [];
async function fakeFetch(url, opts) {
    chamadas.push({ url, body: JSON.parse(opts.body), method: opts.method });
    if (cenario === 'erro') return { ok: false, json: async () => ({ error: 'Não foi possível organizar agora.' }) };
    return {
        ok: true,
        json: async () => ({ nota: 'S: dor 3 ao subir escada\nP: segue progressão', dor_eva: 3, funcao: null,
                             faltou: ['amplitude de flexão'] }),
    };
}

global.window = {};
require(script);
window.ThreeHealthScribe.init(root, fakeFetch);
(async () => {
    await els['[data-organize]'].fire('click');
    const saida = {
        chamadas,
        nota: els['[data-dictation-field]'].value,
        dor: els['input[name="dor_eva"]'].value,
        funcao: els['input[name="funcao"]'].value,
        status: els['[data-organize-status]'].textContent,
        erro: els['[data-organize-status]'].classList.contains('is-error'),
        desfazerVisivel: !els['[data-organize-undo]'].hidden,
        botaoLiberado: !els['[data-organize]'].disabled,
    };
    if (cenario === 'desfazer') {
        await els['[data-organize-undo]'].fire('click');
        saida.depoisDeDesfazer = els['[data-dictation-field]'].value;
        saida.desfazerVisivelDepois = !els['[data-organize-undo]'].hidden;
    }
    process.stdout.write(JSON.stringify(saida));
})();
