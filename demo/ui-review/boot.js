// 只在审核页里用：先于应用运行，按地址里的 ?demo= 设好主题和语言，并按需让指定接口失败。
(() => {
  const given = new URLSearchParams(location.search).get('demo');
  const state = given ? JSON.parse(given) : {};
  if (state.theme) localStorage.setItem('vibebaton.theme', state.theme);
  if (state.locale) localStorage.setItem('vibebaton.locale', state.locale);
  let failing = state.fail ?? [];
  const realFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const url = new URL(typeof input === 'string' ? input : input.url ?? input, location.href);
    if (failing.some((path) => url.pathname === path)) {
      return Promise.resolve(new Response(JSON.stringify({ error: '审核页模拟的加载失败' }), { status: 500, headers: { 'Content-Type': 'application/json' } }));
    }
    return realFetch(input, init);
  };
  addEventListener('message', (event) => {
    if (event.source !== parent || event.data?.type !== 'vb-demo') return;
    if (event.data.fail) failing = event.data.fail;
    if (event.data.theme) {
      localStorage.setItem('vibebaton.theme', event.data.theme);
      document.documentElement.dataset.theme = event.data.theme;
    }
    if (event.data.hash !== undefined) location.hash = event.data.hash;
  });
  const tell = () => parent.postMessage({ type: 'vb-demo-at', hash: location.hash }, '*');
  addEventListener('hashchange', tell);
  addEventListener('load', tell);
})();
