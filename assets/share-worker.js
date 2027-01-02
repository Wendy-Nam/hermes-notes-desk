// Only receive an explicit Android Web Share Target navigation. No fetch proxy,
// caches, note data or third-party requests. The draft travels in the URL fragment.
self.addEventListener('fetch', event => {
  const request = event.request;
  const home = self.registration.scope;
  if (request.method !== 'POST' || request.mode !== 'navigate' || request.url !== new URL('share', home).href) return;
  event.respondWith((async () => {
    let value = '';
    try {
      const form = await request.formData();
      for (const field of ['url', 'text', 'title']) {
        const text = form.get(field);
        if (typeof text === 'string' && text.length <= 8192 && /https?:\/\//i.test(text)) {
          value = text;
          break;
        }
      }
    } catch { /* The receiving page displays a short, non-destructive fallback. */ }
    return Response.redirect(home + '#' + new URLSearchParams({'nd-share':value || 'invalid'}), 303);
  })());
});
