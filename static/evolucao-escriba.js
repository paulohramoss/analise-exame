/* Three Health — escriba da sessão (prontuário do paciente).
 *
 * O profissional dita (ou escreve) a sessão no campo da nota da evolução e
 * clica em "Organizar com IA": o texto vai para /pacientes/<id>/evolucoes/organizar
 * e volta em SOAP (Subjetivo, Objetivo, Avaliação, Plano), com a dor e a função
 * quando foram ditas. Nada é salvo aqui: ele confere e salva pelo formulário.
 * "Desfazer" devolve o texto ditado original.
 */
(function () {
    'use strict';

    function init(root, fetchFn) {
        const button = root.querySelector('[data-organize]');
        const undo = root.querySelector('[data-organize-undo]');
        const status = root.querySelector('[data-organize-status]');
        const nota = root.querySelector('[data-dictation-field]');
        const dor = root.querySelector('input[name="dor_eva"]');
        const funcao = root.querySelector('input[name="funcao"]');
        const dictationStatus = root.querySelector('[data-eval-status]');  // aviso do ditado, se houver
        let original = null;

        function setStatus(text, isError) {
            status.textContent = text || '';
            status.classList.toggle('is-error', Boolean(isError));
        }

        button.addEventListener('click', async () => {
            const ditado = nota.value.trim();
            if (ditado.length < 15) {
                setStatus('Dite ou escreva um pouco mais sobre a sessão antes de organizar.', true);
                nota.focus();
                return;
            }
            button.disabled = true;
            setStatus('Organizando a evolução…');
            try {
                const response = await fetchFn(button.dataset.organizeUrl, {
                    method: 'POST',
                    headers: { 'Content-Type': 'application/json', Accept: 'application/json' },
                    body: JSON.stringify({ ditado }),
                });
                const data = await response.json().catch(() => ({}));
                if (!response.ok || !data.nota) {
                    setStatus(data.error || 'Não foi possível organizar agora. O texto continua no campo.', true);
                    return;
                }
                original = nota.value;
                nota.value = data.nota;
                // Números só entram se o profissional ainda não os preencheu.
                if (dor && dor.value === '' && data.dor_eva !== null && data.dor_eva !== undefined) dor.value = data.dor_eva;
                if (funcao && funcao.value === '' && data.funcao !== null && data.funcao !== undefined) funcao.value = data.funcao;
                undo.hidden = false;
                if (dictationStatus) dictationStatus.textContent = '';
                const faltou = (data.faltou || []).filter(Boolean);
                setStatus('Evolução organizada. Confira antes de salvar.' + (faltou.length ? ` Vale registrar: ${faltou.join('; ')}.` : ''));
            } catch (e) {
                setStatus('Sem conexão. O texto ditado continua no campo.', true);
            } finally {
                button.disabled = false;
            }
        });

        undo.addEventListener('click', () => {
            if (original === null) return;
            nota.value = original;
            original = null;
            undo.hidden = true;
            setStatus('Texto ditado restaurado.');
        });

        return { getOriginal: () => original };
    }

    function boot() {
        document.querySelectorAll('[data-session-scribe]').forEach(root => init(root, window.fetch.bind(window)));
    }

    if (typeof document !== 'undefined') {
        if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
        else boot();
    }
    if (typeof window !== 'undefined') window.ThreeHealthScribe = { init };
})();
