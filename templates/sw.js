/* Three Health — service worker.
   De propósito, NÃO guarda páginas, laudos, imagens nem respostas da API: são
   dados de saúde e não devem ficar no aparelho. Só a página "sem conexão". */
const CACHE = 'three-health-offline-{{ BUILD_VERSION }}';
const OFFLINE = '{{ offline_url }}';

self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE)
            .then(cache => cache.add(new Request(OFFLINE, { cache: 'reload' })))
            .then(() => self.skipWaiting())
    );
});

self.addEventListener('activate', event => {
    event.waitUntil(
        caches.keys()
            .then(keys => Promise.all(keys.filter(key => key !== CACHE).map(key => caches.delete(key))))
            .then(() => self.clients.claim())
    );
});

self.addEventListener('fetch', event => {
    // Envio de exame (POST), streaming e estáticos seguem direto para a rede.
    if (event.request.mode !== 'navigate' || event.request.method !== 'GET') return;
    event.respondWith(fetch(event.request).catch(() => caches.match(OFFLINE)));
});
