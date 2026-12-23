/* Three Health — avaliação do profissional por ditado (formulário de envio).
 *
 * O fisioterapeuta dita a avaliação que já faria de qualquer jeito (onde dói,
 * testes positivos, função, objetivo do paciente) e o texto aparece no campo
 * "clinical_evaluation", para ele conferir e corrigir antes de enviar. A
 * transcrição é a do próprio navegador (Web Speech API): nenhum áudio chega ao
 * servidor e não há custo de IA — o Gemini pode ficar desligado.
 *
 * Chrome, Edge e Safari (computador e celular) ditam; o Firefox não. Sem
 * suporte, o botão some e fica a dica do microfone do teclado do celular.
 * O reconhecimento é feito pelo Google (Chrome/Edge) ou pela Apple (Safari).
 */
(function () {
    'use strict';

    const MAX_CHARS = 6000;

    function formatTime(seconds) {
        const m = Math.floor(seconds / 60);
        const s = Math.floor(seconds % 60);
        return `${m}:${String(s).padStart(2, '0')}`;
    }

    // Junta o trecho ditado ao que já está no campo, com espaço e limite de tamanho.
    function appendText(current, addition) {
        const piece = String(addition || '').trim();
        if (!piece) return current;
        const base = String(current || '').replace(/\s+$/, '');
        const joined = base ? `${base} ${piece}` : piece.charAt(0).toUpperCase() + piece.slice(1);
        return joined.slice(0, MAX_CHARS);
    }

    function speechLang(doc) {
        const select = doc.getElementById && doc.getElementById('laudo_idioma');
        return select && select.value === 'en' ? 'en-US' : 'pt-BR';
    }

    function init(root, win, doc) {
        const Recognition = win.SpeechRecognition || win.webkitSpeechRecognition;
        const button = root.querySelector('[data-eval-dictate]');
        const label = root.querySelector('[data-eval-dictate-label]') || button;
        const timer = root.querySelector('[data-eval-timer]');
        const status = root.querySelector('[data-eval-status]');
        // Campo de destino: o marcado na página (ex.: nota da evolução) ou o da avaliação no envio.
        const field = root.querySelector('[data-dictation-field]') || root.querySelector('textarea[name="clinical_evaluation"]');
        const idleLabel = (root.dataset && root.dataset.dictationLabel) || 'Ditar avaliação';
        const hint = (root.dataset && root.dataset.dictationHint)
            || 'Ouvindo… fale onde dói, os testes, a função e o que o paciente quer voltar a fazer.';
        const unsupported = root.querySelector('[data-eval-unsupported]');

        if (!Recognition) {
            button.hidden = true;
            if (unsupported) unsupported.hidden = false;
            return null;
        }

        let recognition = null;
        let active = false;      // o profissional quer continuar ditando
        let startedAt = 0;
        let tick = null;

        function setStatus(text, isError) {
            status.textContent = text || '';
            status.classList.toggle('is-error', Boolean(isError));
        }

        function stop(message, isError) {
            active = false;
            if (recognition) {
                try { recognition.stop(); } catch (e) { /* já parado */ }
            }
            win.clearInterval(tick);
            button.classList.remove('is-recording');
            label.textContent = idleLabel;
            timer.textContent = '';
            setStatus(message || (field.value.trim() ? 'Ditado encerrado. Confira o texto antes de enviar.' : ''), isError);
        }

        function begin() {
            recognition = new Recognition();
            recognition.lang = speechLang(doc);
            recognition.continuous = true;
            recognition.interimResults = true;
            recognition.onresult = event => {
                let interim = '';
                for (let i = event.resultIndex; i < event.results.length; i++) {
                    const result = event.results[i];
                    if (result.isFinal) field.value = appendText(field.value, result[0].transcript);
                    else interim += result[0].transcript;
                }
                setStatus(interim ? `Ouvindo… "${interim.trim()}"` : 'Ouvindo…');
            };
            recognition.onerror = event => {
                if (event.error === 'no-speech' || event.error === 'aborted') return;  // pausa: segue
                if (event.error === 'not-allowed' || event.error === 'service-not-allowed') {
                    stop('Sem acesso ao microfone. Permita o microfone para este site ou escreva a avaliação.', true);
                } else if (event.error === 'network') {
                    stop('O ditado precisa de internet. Tente de novo ou escreva a avaliação.', true);
                } else {
                    stop('O ditado parou. Tente de novo ou escreva a avaliação.', true);
                }
            };
            // O navegador encerra depois de uma pausa longa: reinicia enquanto o profissional não parar.
            recognition.onend = () => {
                if (active) {
                    try { recognition.start(); } catch (e) { stop(); }
                }
            };
            recognition.start();
        }

        button.addEventListener('click', () => {
            if (active) { stop(); return; }
            active = true;
            try {
                begin();
            } catch (e) {
                stop('Não foi possível iniciar o ditado. Escreva a avaliação.', true);
                return;
            }
            startedAt = Date.now();
            button.classList.add('is-recording');
            label.textContent = 'Parar ditado';
            setStatus(hint);
            timer.textContent = '0:00';
            tick = win.setInterval(() => { timer.textContent = formatTime((Date.now() - startedAt) / 1000); }, 500);
            field.focus();
        });

        // Enviar o formulário encerra o ditado (o texto já está no campo).
        const form = field.form;
        if (form) form.addEventListener('submit', () => { if (active) stop(); });

        return { stop, isActive: () => active };
    }

    function boot() {
        document.querySelectorAll('[data-eval-dictation]').forEach(root => init(root, window, document));
    }

    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
        else boot();
    }

    if (typeof window !== 'undefined') window.ThreeHealthDictation = { init, appendText, formatTime, speechLang };
})();
