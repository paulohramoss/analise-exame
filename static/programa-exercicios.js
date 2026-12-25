/* Prescrição de exercícios no prontuário: monta as linhas do programa a partir
 * da biblioteca (com a referência do estudo), adiciona exercício livre, remove
 * linha e copia o link do paciente. Nada é salvo até o profissional enviar. */
(function () {
    'use strict';

    function addItem(root, data) {
        const tpl = root.querySelector('[data-program-template]');
        const list = root.querySelector('[data-program-items]');
        if (!tpl || !list) return null;
        const node = tpl.content.firstElementChild.cloneNode(true);
        const set = (name, value) => {
            const input = node.querySelector(`[name="${name}"]`);
            if (input && value != null) input.value = value;
        };
        if (data) {
            set('ex_id', data.id);
            set('ex_nome', data.nome);
            set('ex_series', data.series);
            set('ex_repeticoes', data.repeticoes);
            set('ex_frequencia', data.frequencia);
            const ref = node.querySelector('[data-program-ref]');
            if (ref && data.ref) {
                ref.textContent = (data.indicacao ? `Indicação: ${data.indicacao}. ` : '') + `Base: ${data.ref}`;
                ref.hidden = false;
            }
        }
        list.appendChild(node);
        toggleEmpty(root);
        return node;
    }

    function toggleEmpty(root) {
        const empty = root.querySelector('[data-program-empty]');
        if (empty) empty.hidden = root.querySelectorAll('[data-program-items] [data-program-item]').length > 0;
    }

    function init(root) {
        const library = root.querySelector('[data-program-library]');
        if (library) {
            library.addEventListener('change', () => {
                const opt = library.selectedOptions[0];
                if (!opt || !opt.value) return;
                addItem(root, { id: opt.value, ...opt.dataset });
                library.value = '';
            });
        }
        const add = root.querySelector('[data-program-add]');
        if (add) {
            add.addEventListener('click', () => {
                const node = addItem(root, null);
                const nome = node && node.querySelector('[name="ex_nome"]');
                if (nome) nome.focus();
            });
        }
        root.addEventListener('click', (event) => {
            const remove = event.target.closest('[data-program-remove]');
            if (remove) {
                const item = remove.closest('[data-program-item]');
                if (item) item.remove();
                toggleEmpty(root);
            }
        });
        const copy = root.querySelector('[data-program-copy]');
        const link = root.querySelector('[data-program-link]');
        if (copy && link) {
            copy.addEventListener('click', () => {
                const done = () => window.showToast && window.showToast('Link copiado.', 'success');
                if (window.copyToClipboard) window.copyToClipboard(link.value).then(done, () => link.select());
                else link.select();
            });
        }
    }

    function initAll() {
        document.querySelectorAll('[data-exercise-program]').forEach(init);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', initAll);
    else initAll();

    window.ThreeHealthProgram = { init, addItem };
})();
