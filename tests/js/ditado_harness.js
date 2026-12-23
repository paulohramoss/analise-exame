// Harness do ditado (static/avaliacao-ditado.js) com um DOM mínimo e um
// reconhecimento de voz falso. Uso: node ditado_harness.js <script> <cenario>
'use strict';

function element(extra) {
    const listeners = {};
    const classes = new Set();
    return Object.assign({
        hidden: false, textContent: '', value: '', focused: false,
        classList: { add: c => classes.add(c), remove: c => classes.delete(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)), contains: c => classes.has(c) },
        addEventListener: (ev, fn) => { (listeners[ev] = listeners[ev] || []).push(fn); },
        fire: ev => (listeners[ev] || []).forEach(fn => fn()),
        focus() { this.focused = true; },
    }, extra || {});
}

const [script, cenario] = process.argv.slice(2);
const form = element();
const els = {
    '[data-eval-dictate]': element(),
    '[data-eval-dictate-label]': element({ textContent: 'Ditar avaliação' }),
    '[data-eval-timer]': element(),
    '[data-eval-status]': element(),
    'textarea[name="clinical_evaluation"]': element({ value: cenario === 'texto_existente' ? 'Dor medial.' : '', form }),
    '[data-eval-unsupported]': element({ hidden: true }),
};
const root = { querySelector: sel => els[sel] || null };
const idioma = { value: cenario === 'ingles' ? 'en' : 'pt-BR' };
const doc = { readyState: 'complete', querySelectorAll: () => [], getElementById: id => (id === 'laudo_idioma' ? idioma : null) };

const instancias = [];
class FakeRecognition {
    constructor() { this.starts = 0; this.stopped = false; instancias.push(this); }
    start() { this.starts += 1; }
    stop() { this.stopped = true; }
}
function resultado(texto, final) { const r = [{ transcript: texto }]; r.isFinal = final; return r; }

global.window = {};
global.document = doc;
require(script);
const win = { setInterval: () => 1, clearInterval: () => {} };
if (cenario !== 'sem_suporte') win.webkitSpeechRecognition = FakeRecognition;

const ctrl = window.ThreeHealthDictation.init(root, win, doc);
const saida = { suporte: Boolean(ctrl) };
if (ctrl) {
    els['[data-eval-dictate]'].fire('click');
    const rec = instancias[0];
    saida.lang = rec.lang; saida.continuo = rec.continuous; saida.parcial = rec.interimResults;
    saida.rotuloGravando = els['[data-eval-dictate-label]'].textContent;
    rec.onresult({ resultIndex: 0, results: [resultado('dor anterior no joelho direito', false)] });
    saida.previa = els['[data-eval-status]'].textContent;
    saida.campoDuranteParcial = els['textarea[name="clinical_evaluation"]'].value;
    rec.onresult({ resultIndex: 0, results: [resultado('dor anterior no joelho direito', true), resultado(' Clarke positivo', false)] });
    rec.onresult({ resultIndex: 1, results: [resultado('dor anterior no joelho direito', true), resultado('Clarke positivo', true)] });
    rec.onerror({ error: 'no-speech' });   // pausa: não para
    rec.onend();                            // o navegador encerrou sozinho: reinicia
    saida.reinicios = rec.starts;
    if (cenario === 'sem_permissao') {
        rec.onerror({ error: 'not-allowed' });
        saida.erro = els['[data-eval-status]'].textContent;
        saida.erroMarcado = els['[data-eval-status]'].classList.contains('is-error');
    } else {
        els['[data-eval-dictate]'].fire('click');   // parar
    }
    saida.ativo = ctrl.isActive();
    saida.parou = rec.stopped;
    rec.onend();
    saida.reiniciosDepoisDeParar = rec.starts;
    saida.campo = els['textarea[name="clinical_evaluation"]'].value;
    saida.rotuloFinal = els['[data-eval-dictate-label]'].textContent;
    saida.status = els['[data-eval-status]'].textContent;
} else {
    saida.botaoEscondido = els['[data-eval-dictate]'].hidden;
    saida.dicaVisivel = !els['[data-eval-unsupported]'].hidden;
}
saida.limite = window.ThreeHealthDictation.appendText('a'.repeat(5995), 'bcdefghij').length;
process.stdout.write(JSON.stringify(saida));
