/* Three Health — exibição do laudo (resultado, laudo salvo, teste gratuito).
 *
 *   renderLaudoInto(element, markdownText)  // converte o laudo e insere no elemento
 *   stageLabel(stage)                       // texto da etapa da análise em andamento
 *
 * O texto do laudo vem da IA (e pode ser influenciado por prompt injection):
 * ele é ESCAPADO antes de qualquer conversão, e só as tags geradas aqui
 * (h2–h4, p, ul/ol/li, blockquote, table, strong, em, section) entram como HTML.
 * A seção "0. SINAIS DE ALERTA" vira um bloco destacado: vermelho quando há
 * [ALERTA], neutro quando o laudo diz "Nenhum sinal de alerta".
 * Uma implementação só, para a tela e o PDF ficarem iguais nas três páginas.
 */
(function () {
    'use strict';

    function escapeHtml(text) {
        return String(text)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function inline(escaped) {
        return escaped
            .replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>')
            .replace(/(^|[^*])\*(?!\s)(.+?)\*(?!\*)/g, '$1<em>$2</em>');
    }

    // Há alerta se a seção 0 traz [ALERTA] ou não diz que não há nenhum.
    // As linhas são aparadas como no renderizador: o laudo salvo chega indentado
    // (textContent do template) e com \r\n.
    function hasAlert(text) {
        const normalized = String(text || '').replace(/\r\n?/g, '\n').split('\n').map(l => l.trim()).join('\n');
        const match = /^#{1,4}\s*0\s*[.)]\s*SINAIS DE ALERTA[^\n]*\n([\s\S]*?)(?=^#{1,4}\s|(?![\s\S]))/im.exec(normalized);
        if (!match) return false;
        const body = match[1];
        return /\[ALERTA\]/i.test(body) || (body.trim() !== '' && !/nenhum sinal de alerta/i.test(body));
    }

    function renderLaudoMarkdown(text) {
        const lines = String(text || '').replace(/\r\n?/g, '\n').split('\n');
        const out = [];
        let alertOpen = false;  // dentro da seção 0 (<section class="laudo-alertas">)
        let reasoningOpen = false;  // dentro do raciocínio clínico (<section class="laudo-raciocinio">)
        let paragraph = [];
        let list = null;        // { tag: 'ul' | 'ol', items: [] }
        let quote = [];
        let table = [];         // linhas "| a | b |" de uma tabela markdown

        function flushParagraph() {
            if (paragraph.length) out.push('<p>' + paragraph.map(inline).join('<br>') + '</p>');
            paragraph = [];
        }
        function flushList() {
            if (list) out.push('<' + list.tag + '>' + list.items.map(i => '<li>' + inline(i) + '</li>').join('') + '</' + list.tag + '>');
            list = null;
        }
        function flushQuote() {
            if (quote.length) out.push('<blockquote>' + quote.map(inline).join('<br>') + '</blockquote>');
            quote = [];
        }
        function splitRow(line) {
            return line.replace(/^\|/, '').replace(/\|$/, '').split('|').map(cell => cell.trim());
        }
        function flushTable() {
            if (!table.length) return;
            const rows = table.filter(line => !/^\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?$/.test(line));
            const [head, ...body] = rows.map(splitRow);
            out.push('<div class="laudo-table-wrap"><table class="laudo-table"><thead><tr>'
                + head.map(c => '<th>' + inline(c) + '</th>').join('') + '</tr></thead><tbody>'
                + body.map(r => '<tr>' + r.map(c => '<td>' + inline(c) + '</td>').join('') + '</tr>').join('')
                + '</tbody></table></div>');
            table = [];
        }
        function flushAll() { flushParagraph(); flushList(); flushQuote(); flushTable(); }

        for (const raw of lines) {
            const line = escapeHtml(raw.trim());
            if (!line) { flushAll(); continue; }

            if (line.startsWith('|')) {
                flushParagraph(); flushList(); flushQuote();
                table.push(line);
                continue;
            }
            flushTable();

            const heading = /^(#{1,4})\s+(.+)$/.exec(line);
            if (heading) {
                flushAll();
                if (alertOpen) { out.push('</section>'); alertOpen = false; }
                // O raciocínio (core/raciocinio.py) tem subtítulos "###": só um "##" o encerra.
                if (reasoningOpen && heading[1].length <= 2) { out.push('</section>'); reasoningOpen = false; }
                if (heading[1].length <= 2 && /^(RACIOC[IÍ]NIO CL[IÍ]NICO|CLINICAL REASONING)/i.test(heading[2])) {
                    out.push('<section class="laudo-raciocinio">');
                    reasoningOpen = true;
                }
                if (/^0\s*[.)]\s*SINAIS DE ALERTA/i.test(heading[2])) {
                    out.push('<section class="laudo-alertas ' + (hasAlert(text) ? 'has-alert' : 'no-alert') + '">');
                    alertOpen = true;
                }
                const level = Math.min(heading[1].length + 1, 4);   // # → h2, ## → h3, ### → h4
                out.push('<h' + level + '>' + inline(heading[2]) + '</h' + level + '>');
                continue;
            }
            const quoted = /^&gt;\s?(.*)$/.exec(line);
            if (quoted) { flushParagraph(); flushList(); quote.push(quoted[1]); continue; }

            const bullet = /^[-*•]\s+(.+)$/.exec(line);
            const numbered = /^\d+[.)]\s+(.+)$/.exec(line);
            if (bullet || numbered) {
                flushParagraph(); flushQuote();
                const tag = bullet ? 'ul' : 'ol';
                if (!list || list.tag !== tag) { flushList(); list = { tag, items: [] }; }
                list.items.push((bullet || numbered)[1]);
                continue;
            }
            if (/^(-{3,}|\*{3,}|_{3,})$/.test(line)) { flushAll(); continue; }

            flushList(); flushQuote();
            paragraph.push(line);
        }
        flushAll();
        if (alertOpen) out.push('</section>');
        if (reasoningOpen) out.push('</section>');
        return out.join('\n');
    }

    function renderLaudoInto(element, text) {
        element.innerHTML = renderLaudoMarkdown(text);
    }

    const STAGES = {
        na_fila: 'Na fila — aguardando um analisador livre',
        verificando_imagens: 'Verificando se as imagens são de exame',
        identificando_regiao:'Identificando a região anatômica',
        analisando: 'Analisando as imagens com os modelos de IA',
        consenso: 'Gerando o laudo de consenso entre os modelos',
        marcando_achados: 'Marcando os achados nas imagens',
        ouvindo_avaliacao: 'Ouvindo a sua avaliação',
        raciocinio: 'Montando o raciocínio clínico',
        traduzindo: 'Traduzindo o laudo para o inglês',
        lendo_valores: 'Lendo os valores do relatório',
        interpretando: 'Interpretando os resultados',
        salvando: 'Salvando o laudo',
    };

    function stageLabel(stage) {
        return STAGES[stage] || '';
    }

    /* Metadados do PDF — os mesmos campos, na mesma ordem, nas três páginas.
       O laudo nunca expõe o fornecedor/modelo de IA usado: sempre "Software próprio". */
    function laudoPdfMeta(exam, _consensus, lang) {
        exam = exam || {};
        const refs = Number(exam.references_used || 0);
        if (lang === 'en') {
            return [
                { label: /follicle|transvaginal/i.test(exam.exam_type || '') ? 'Exam' : 'Region', value: exam.exam_type || '—' },
                { label: 'Images analyzed', value: String(exam.num_images || 1) },
                { label: 'References used', value: refs > 0 ? `${refs} ${refs === 1 ? 'image' : 'images'}` : 'None' },
                { label: 'AI analysis', value: 'Proprietary software' },
            ];
        }
        return [
            { label: /folicular|transvaginal/i.test(exam.exam_type || '') ? 'Exame' : 'Região', value: exam.exam_type || '—' },
            { label: 'Imagens analisadas', value: String(exam.num_images || 1) },
            { label: 'Referências usadas', value: refs > 0 ? `${refs} ${refs === 1 ? 'imagem' : 'imagens'}` : 'Sem referência' },
            { label: 'Análise por IA', value: 'Software próprio' },
        ];
    }

    window.laudoPdfMeta = laudoPdfMeta;
    window.renderLaudoMarkdown = renderLaudoMarkdown;
    window.renderLaudoInto = renderLaudoInto;
    window.stageLabel = stageLabel;
})();
