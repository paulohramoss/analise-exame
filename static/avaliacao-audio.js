/* Three Health — avaliação do profissional em áudio (formulário de envio).
 *
 * O fisioterapeuta grava a avaliação que já faria de qualquer jeito (onde dói,
 * testes positivos, função, objetivo do paciente) ou escolhe um áudio pronto
 * (nota de voz do WhatsApp, gravador do celular). O áudio vira WAV mono de
 * 16 kHz — formato que o Gemini transcreve sempre — e vai no campo
 * "evaluation_audio" do formulário. Se o navegador não conseguir converter um
 * arquivo escolhido, ele segue no formato original (o servidor confere).
 *
 * O áudio não é gravado em lugar nenhum: só é transcrito (core/raciocinio.py).
 */
(function () {
    'use strict';

    const MAX_SECONDS = 4 * 60;
    const MAX_BYTES = 12 * 1024 * 1024;
    const SAMPLE_RATE = 16000;

    function toast(message, kind) {
        if (window.showToast) window.showToast(message, kind || 'warning', 6000);
    }

    function formatTime(seconds) {
        const m = Math.floor(seconds / 60);
        const s = Math.floor(seconds % 60);
        return `${m}:${String(s).padStart(2, '0')}`;
    }

    // PCM float [-1, 1] mono → WAV 16-bit.
    function encodeWav(samples, sampleRate) {
        const buffer = new ArrayBuffer(44 + samples.length * 2);
        const view = new DataView(buffer);
        const writeString = (offset, text) => { for (let i = 0; i < text.length; i++) view.setUint8(offset + i, text.charCodeAt(i)); };
        writeString(0, 'RIFF');
        view.setUint32(4, 36 + samples.length * 2, true);
        writeString(8, 'WAVE');
        writeString(12, 'fmt ');
        view.setUint32(16, 16, true);
        view.setUint16(20, 1, true);           // PCM
        view.setUint16(22, 1, true);           // mono
        view.setUint32(24, sampleRate, true);
        view.setUint32(28, sampleRate * 2, true);
        view.setUint16(32, 2, true);
        view.setUint16(34, 16, true);
        writeString(36, 'data');
        view.setUint32(40, samples.length * 2, true);
        let offset = 44;
        for (let i = 0; i < samples.length; i++, offset += 2) {
            const x = Math.max(-1, Math.min(1, samples[i]));
            view.setInt16(offset, x < 0 ? x * 0x8000 : x * 0x7FFF, true);
        }
        return new Blob([buffer], { type: 'audio/wav' });
    }

    // Qualquer áudio que o navegador saiba tocar → WAV mono 16 kHz (até MAX_SECONDS).
    async function toWav(blob) {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        const ctx = new AudioCtx();
        try {
            const decoded = await ctx.decodeAudioData(await blob.arrayBuffer());
            const seconds = Math.min(decoded.duration, MAX_SECONDS);
            const offline = new OfflineAudioContext(1, Math.ceil(seconds * SAMPLE_RATE), SAMPLE_RATE);
            const source = offline.createBufferSource();
            source.buffer = decoded;
            source.connect(offline.destination);   // mistura os canais em mono
            source.start(0);
            const rendered = await offline.startRendering();
            return { wav: encodeWav(rendered.getChannelData(0), SAMPLE_RATE), seconds, cut: decoded.duration > MAX_SECONDS };
        } finally {
            if (ctx.close) ctx.close();
        }
    }

    function init(root) {
        const recordBtn = root.querySelector('[data-eval-record]');
        const recordLabel = root.querySelector('[data-eval-record-label]') || recordBtn;
        const timer = root.querySelector('[data-eval-timer]');
        const player = root.querySelector('[data-eval-player]');
        const removeBtn = root.querySelector('[data-eval-remove]');
        const fileInput = root.querySelector('[data-eval-file]');
        const fieldInput = root.querySelector('input[name="evaluation_audio"]');
        const status = root.querySelector('[data-eval-status]');
        let recorder = null;
        let chunks = [];
        let startedAt = 0;
        let tick = null;

        function setStatus(text, isError) {
            status.textContent = text || '';
            status.classList.toggle('is-error', Boolean(isError));
        }

        function setAudio(file, label) {
            const transfer = new DataTransfer();
            if (file) transfer.items.add(file);
            fieldInput.files = transfer.files;
            if (player.src) URL.revokeObjectURL(player.src);
            player.hidden = !file;
            removeBtn.hidden = !file;
            player.src = file ? URL.createObjectURL(file) : '';
            setStatus(label || '');
        }

        async function useBlob(blob, origem) {
            setStatus('Preparando o áudio…');
            try {
                const { wav, seconds, cut } = await toWav(blob);
                if (wav.size > MAX_BYTES) throw new Error('grande');
                setAudio(new File([wav], 'avaliacao.wav', { type: 'audio/wav' }),
                    `${origem} · ${formatTime(seconds)}${cut ? ' (cortado em 4 minutos)' : ''} — será transcrito e não fica gravado.`);
            } catch (e) {
                // Navegador não converteu (ex.: Safari com OPUS): manda o original, se couber.
                if (blob instanceof File && blob.size <= MAX_BYTES) {
                    setAudio(blob, `${origem} — será transcrito e não fica gravado.`);
                } else {
                    setAudio(null);
                    setStatus('Não foi possível usar este áudio. Grave de novo ou escreva a avaliação.', true);
                }
            }
        }

        function stopRecording() {
            if (recorder && recorder.state !== 'inactive') recorder.stop();
        }

        recordBtn.addEventListener('click', async () => {
            if (recorder && recorder.state === 'recording') { stopRecording(); return; }
            if (!navigator.mediaDevices || !window.MediaRecorder) {
                toast('Este navegador não grava áudio. Escolha um arquivo de áudio ou escreva a avaliação.');
                return;
            }
            let stream;
            try {
                stream = await navigator.mediaDevices.getUserMedia({ audio: true });
            } catch (e) {
                toast('Sem acesso ao microfone. Permita o microfone para este site ou escreva a avaliação.');
                return;
            }
            chunks = [];
            recorder = new MediaRecorder(stream);
            recorder.ondataavailable = ev => { if (ev.data && ev.data.size) chunks.push(ev.data); };
            recorder.onstop = () => {
                stream.getTracks().forEach(t => t.stop());
                clearInterval(tick);
                recordBtn.classList.remove('is-recording');
                recordLabel.textContent = 'Gravar de novo';
                useBlob(new Blob(chunks, { type: recorder.mimeType || 'audio/webm' }), 'Gravação');
            };
            recorder.start();
            startedAt = Date.now();
            recordBtn.classList.add('is-recording');
            recordLabel.textContent = 'Parar gravação';
            setAudio(null, 'Gravando… fale onde dói, os testes, a função e o que o paciente quer voltar a fazer.');
            timer.textContent = '0:00';
            tick = setInterval(() => {
                const elapsed = (Date.now() - startedAt) / 1000;
                timer.textContent = formatTime(elapsed);
                if (elapsed >= MAX_SECONDS) stopRecording();
            }, 250);
        });

        fileInput.addEventListener('change', () => {
            const file = fileInput.files && fileInput.files[0];
            fileInput.value = '';
            if (!file) return;
            if (file.size > 40 * 1024 * 1024) {
                setStatus('Arquivo de áudio grande demais. Use um áudio de até 4 minutos.', true);
                return;
            }
            timer.textContent = '';
            useBlob(file, file.name);
        });

        removeBtn.addEventListener('click', () => {
            setAudio(null);
            timer.textContent = '';
            recordLabel.textContent = 'Gravar avaliação';
        });
    }

    function boot() {
        document.querySelectorAll('[data-eval-audio]').forEach(init);
    }

    if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
    else boot();

    window.ThreeHealthEvalAudio = { encodeWav, formatTime };
})();
