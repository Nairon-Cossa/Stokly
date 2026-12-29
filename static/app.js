'use strict';

const $ = (s) => document.querySelector(s);
const app = $('#app');
const modal = $('#modal');

let me = null;
let page = 'dashboard';
let seq = 0;
let cache = {};
let signupEnabled = true;
let idleSeconds = 1800;
let idleTimer = null;
let lastActivity = Date.now();
let lastHeartbeat = 0;
let installPrompt = null;
let drawerOpen = false;

const E = (v) =>
  String(v ?? '').replace(/[&<>"']/g, (c) =>
    ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])
  );

const money = (v) =>
  Number((v || 0) / 100).toLocaleString('pt-PT', { minimumFractionDigits: 2, maximumFractionDigits: 2 }) + ' MT';
const qty = (v) => Number((v || 0) / 1000).toLocaleString('pt-PT', { maximumFractionDigits: 3 });
const localDate = (v) =>
  v
    ? new Date(/[zZ]|[+-]\d\d:\d\d$/.test(v) ? v : v.replace(' ', 'T') + 'Z').toLocaleString('pt-PT', {
        timeZone: 'Africa/Maputo',
      })
    : '—';
const today = () => new Date(Date.now() + 7200000).toISOString().slice(0, 10);
const first = () => today().slice(0, 7) + '-01';
const owner = () => me?.role === 'owner';
const admin = () => me?.role === 'superadmin';

const labels = {
  opening: 'Stock inicial',
  purchase: 'Compra',
  sale: 'Venda',
  waste: 'Desperdício',
  count: 'Inventário',
  return: 'Devolução',
  trial: 'Experimental',
  active: 'Activo',
  suspended: 'Suspenso',
};

function setDrawer(open) {
  drawerOpen = Boolean(open);
  const aside = $('#sidenav');
  const backdrop = $('#drawer-backdrop');
  const burger = $('#hamburger');
  if (aside) aside.classList.toggle('open', drawerOpen);
  if (backdrop) backdrop.classList.toggle('open', drawerOpen);
  if (burger) burger.setAttribute('aria-expanded', String(drawerOpen));
  document.body.classList.toggle('drawer-open', drawerOpen);
}

function closeModalIfOpen() {
  if (modal && modal.open) modal.close();
}

function clearSessionState() {
  me = null;
  cache = {};
  setDrawer(false);
  if (idleTimer) {
    clearInterval(idleTimer);
    idleTimer = null;
  }
  closeModalIfOpen();
}

document.addEventListener('keydown', (e) => {
  if (e.key === 'Escape' && drawerOpen) {
    setDrawer(false);
  }
});

async function api(path, method = 'GET', body) {
  const cleanPath = String(path || '').startsWith('/') ? path : '/' + path;
  const h = { 'X-Stokly-Request': '1' };
  if (body !== undefined && !(body instanceof FormData)) {
    h['Content-Type'] = 'application/json';
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 20000);
  let r;
  try {
    r = await fetch('/api' + cleanPath, {
      method,
      headers: h,
      credentials: 'same-origin',
      signal: ctrl.signal,
      body:
        body === undefined
          ? undefined
          : body instanceof FormData
          ? body
          : JSON.stringify(body),
    });
  } catch (err) {
    clearTimeout(timer);
    const reason = err?.name === 'AbortError' ? 'O pedido excedeu o tempo limite.' : 'Sem ligação ao servidor.';
    throw new Error(`${reason} (${cleanPath})`);
  }
  clearTimeout(timer);

  let d;
  try {
    d = await r.json();
  } catch {
    d = { detail: 'Resposta inválida.' };
  }

  if (!r.ok) {
    if (r.status === 401 && me && cleanPath !== '/login') {
      clearSessionState();
      loginView();
    }
    if (r.status === 402 && me) {
      me.expired = true;
      page = 'subscription';
      shell();
    }
    throw new Error(typeof d.detail === 'string' ? d.detail : 'Verifique os dados introduzidos.');
  }
  return d;
}

function toast(s) {
  const t = $('#toast');
  if (!t) return;
  t.textContent = s;
  t.classList.add('show');
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => t.classList.remove('show'), 4000);
}

['pointerdown', 'keydown', 'touchstart', 'mousemove'].forEach((type) =>
  document.addEventListener(
    type,
    () => {
      lastActivity = Date.now();
    },
    { passive: true }
  )
);

function startIdleWatch() {
  if (idleTimer) clearInterval(idleTimer);
  lastActivity = Date.now();
  idleTimer = setInterval(async () => {
    if (me && Date.now() - lastActivity > idleSeconds * 1000) {
      try {
        await api('/logout', 'POST');
      } catch {}
      clearSessionState();
      loginView();
      toast('Sessão terminada por inactividade. Entre novamente.');
    } else if (me && Date.now() - lastActivity < 240000 && Date.now() - lastHeartbeat > 240000) {
      lastHeartbeat = Date.now();
      api('/me').catch(() => {});
    }
  }, 10000);
}

const brand = () => '<div class="brand"><img src="/static/icon.svg" alt="">Stokly<span>.</span></div>';
const field = (label, name, type = 'text', value = '', extra = '') =>
  `<div class="field"><label for="f-${E(name)}">${E(label)}</label><input id="f-${E(name)}" name="${E(name)}" type="${type}" value="${E(value)}" ${extra}></div>`;
const select = (label, name, options, value = '') =>
  `<div class="field"><label for="f-${E(name)}">${E(label)}</label><select id="f-${E(name)}" name="${E(name)}">${options
    .map(([k, v]) => `<option value="${E(k)}" ${String(k) === String(value) ? 'selected' : ''}>${E(v)}</option>`)
    .join('')}</select></div>`;
const action = (s, k, id, cls = 'secondary small') =>
  `<button type="button" data-action="${E(k)}" data-id="${E(id)}" class="${cls}">${E(s)}</button>`;
const badge = (s, cls = '') => `<span class="pill ${cls}">${E(s)}</span>`;
const table = (headers, rows) =>
  `<div class="tablewrap"><table><thead><tr>${headers
    .map((x) => `<th>${E(x)}</th>`)
    .join('')}</tr></thead><tbody>${
    rows.length
      ? rows.map((r) => `<tr>${r.map((x) => `<td>${x}</td>`).join('')}</tr>`).join('')
      : `<tr><td colspan="${headers.length}" class="empty">Nenhum registo encontrado.</td></tr>`
  }</tbody></table></div>`;
const card = (title, body) => `<section class="card section"><h2>${E(title)}</h2>${body}</section>`;
const movementTable = (d) =>
  table(
    [
      'Data',
      'Artigo',
      'Tipo',
      'Quantidade',
      'Saldo',
      'Motivo',
      'Operador',
      ...(owner() ? ['Custo unit.', 'Fornecedor'] : []),
    ],
    d.map((x) => [
      E(localDate(x.created_at)),
      E(x.name),
      E(labels[x.kind] || x.kind),
      E((x.delta > 0 ? '+' : '') + qty(x.delta) + ' ' + x.unit),
      E(qty(x.balance) + ' ' + x.unit),
      E(x.reason),
      E(x.operator),
      ...(owner() ? [E(money(x.unit_cost)), E(x.supplier || '—')] : []),
    ])
  );
const metric = (name, val, sub = '') =>
  `<div class="card metric"><small>${E(name)}</small><strong>${E(val)}</strong>${sub ? `<small>${E(sub)}</small>` : ''}</div>`;
const head = (title, sub, actions = '') =>
  `<div class="pagehead"><div><h1>${E(title)}</h1><p>${E(sub)}</p></div><div class="actions">${actions}</div></div>`;
const link = (s, path) => `<a class="linkbutton" href="/api${E(path)}" download>${E(s)}</a>`;
const search = () =>
  '<div class="toolbar"><input type="search" id="search" placeholder="Pesquisar nesta lista…" aria-label="Pesquisar"></div>';

function bindSearch() {
  const s = $('#search');
  if (!s) return;
  const scope = s.closest('section') || s.parentElement?.parentElement || document;
  const rows = [...scope.querySelectorAll('tbody tr')];
  s.addEventListener('input', () => {
    const q = s.value.trim().toLowerCase();
    rows.forEach((r) => {
      if (r.querySelector('.empty')) return;
      r.classList.toggle('searchhide', q.length > 0 && !r.textContent.toLowerCase().includes(q));
    });
  });
}

function formDialog(title, body, submit, after) {
  setDrawer(false);
  $('#modal-content').innerHTML = `<div class="modalhead"><h2>${E(title)}</h2><button type="button" id="closemodal" class="secondary" aria-label="Fechar">×</button></div><form id="dialogform">${body}<div class="error" id="formerror"></div><div class="formfoot"><button type="button" class="secondary" id="cancelmodal">Cancelar</button><button type="submit">Guardar</button></div></form>`;
  if (!modal.open) modal.showModal();
  $('#closemodal').onclick = $('#cancelmodal').onclick = () => closeModalIfOpen();
  const f = $('#dialogform');
  f.onsubmit = async (e) => {
    e.preventDefault();
    const b = f.querySelector('[type=submit]');
    b.disabled = true;
    $('#formerror').textContent = '';
    try {
      await submit(Object.fromEntries(new FormData(f)), f);
      closeModalIfOpen();
      toast('Operação concluída.');
      await render();
    } catch (err) {
      $('#formerror').textContent = err.message;
    } finally {
      b.disabled = false;
    }
  };
  if (after) after(f);
}

function loginView(signup = false) {
  setDrawer(false);
  app.innerHTML = `<div class="login"><section class="loginstory">${brand()}<h1>O seu stock.<br>Em ordem.</h1><p>Controle ingredientes, bebidas, vendas e desperdícios num único lugar. Feito para pequenos negócios que querem crescer.</p><p>1.000 MT / mês · 14 dias de utilização experimental.</p></section><section class="loginform"><form id="auth"><h1>${signup ? 'Criar a sua empresa' : 'Bem-vindo de volta'}</h1><p class="muted">${signup ? 'Comece a organizar o seu negócio.' : 'Entre na sua conta Stokly.'}</p>${signup ? field('Nome da empresa', 'company', 'text', '', 'required') + field('Seu nome', 'name', 'text', '', 'required') : ''}${field('E-mail', 'email', 'email', '', 'required autocomplete="username"')}${field('Palavra-passe', 'password', 'password', '', `required ${signup ? 'minlength="10" autocomplete="new-password"' : 'autocomplete="current-password"'}`)}<div class="error" id="autherror"></div><button type="submit">${signup ? 'Criar conta' : 'Entrar'}</button>${!signup ? '<button type="button" class="linklike" id="forgot">Esqueci-me da palavra-passe</button>' : ''}${signupEnabled ? `<button type="button" class="linklike" id="switch">${signup ? 'Já tenho conta' : 'Criar conta de empresa'}</button>` : ''}</form></section></div>`;
  if ($('#switch')) $('#switch').onclick = () => loginView(!signup);
  if ($('#forgot')) $('#forgot').onclick = forgotView;
  $('#auth').onsubmit = async (e) => {
    e.preventDefault();
    const b = e.target.querySelector('[type=submit]');
    b.disabled = true;
    $('#autherror').textContent = '';
    try {
      await api(signup ? '/signup' : '/login', 'POST', Object.fromEntries(new FormData(e.target)));
      await boot();
    } catch (err) {
      $('#autherror').textContent = err.message;
    } finally {
      b.disabled = false;
    }
  };
}

function forgotView() {
  setDrawer(false);
  app.innerHTML = `<div class="login"><section class="loginstory">${brand()}<h1>Recuperar acesso.</h1><p>Vamos enviar um link seguro para o endereço de e-mail associado à sua conta.</p></section><section class="loginform"><form id="forgotform"><h1>Recuperar palavra-passe</h1><p class="muted">Introduza o seu e-mail de acesso.</p>${field('E-mail', 'email', 'email', '', 'required autocomplete="email"')}<div class="error" id="forgoterror"></div><button type="submit">Enviar instruções</button><button type="button" class="linklike" id="backlogin">Voltar ao início de sessão</button></form></section></div>`;
  $('#backlogin').onclick = () => loginView();
  $('#forgotform').onsubmit = async (e) => {
    e.preventDefault();
    const b = e.target.querySelector('[type=submit]');
    b.disabled = true;
    try {
      const d = await api('/password-reset/request', 'POST', Object.fromEntries(new FormData(e.target)));
      $('#forgoterror').textContent = d.message + (d.development_token ? ' Token de desenvolvimento: ' + d.development_token : '');
    } catch (err) {
      $('#forgoterror').textContent = err.message;
    } finally {
      b.disabled = false;
    }
  };
}

function resetView(token) {
  setDrawer(false);
  app.innerHTML = `<div class="login"><section class="loginstory">${brand()}<h1>Nova palavra-passe.</h1><p>Escolha uma palavra-passe forte para proteger a sua conta Stokly.</p></section><section class="loginform"><form id="resetform"><h1>Redefinir palavra-passe</h1>${field('Nova palavra-passe', 'password', 'password', '', 'required minlength="10" autocomplete="new-password"')}${field('Confirmar palavra-passe', 'confirm', 'password', '', 'required minlength="10" autocomplete="new-password"')}<div class="error" id="reseterror"></div><button type="submit">Guardar nova palavra-passe</button></form></section></div>`;
  $('#resetform').onsubmit = async (e) => {
    e.preventDefault();
    const d = Object.fromEntries(new FormData(e.target));
    if (d.password !== d.confirm) {
      $('#reseterror').textContent = 'As palavras-passe não coincidem.';
      return;
    }
    try {
      await api('/password-reset/complete', 'POST', { token, password: d.password });
      history.replaceState({}, '', location.pathname);
      toast('Palavra-passe alterada. Entre com a nova palavra-passe.');
      loginView();
    } catch (err) {
      $('#reseterror').textContent = err.message;
    }
  };
}

const menus = {
  owner: [
    ['dashboard', 'Visão geral'],
    ['items', 'Stock'],
    ['products', 'Produtos e receitas'],
    ['sales', 'Vendas'],
    ['movements', 'Movimentos'],
    ['suppliers', 'Fornecedores'],
    ['reports', 'Relatórios'],
    ['excel', 'Excel'],
    ['staff', 'Funcionários'],
    ['audit', 'Actividade'],
    ['subscription', 'Subscrição'],
    ['settings', 'Definições'],
  ],
  staff: [
    ['dashboard', 'Início'],
    ['sales', 'Registar venda'],
    ['items', 'Consultar stock'],
    ['movements', 'Desperdícios'],
    ['settings', 'Minha conta'],
  ],
  superadmin: [
    ['companies', 'Empresas'],
    ['adminpayments', 'Pagamentos'],
    ['settings', 'Minha conta'],
  ],
};

function shell() {
  const list = me.expired ? [['subscription', 'Subscrição'], ['settings', 'Minha conta']] : menus[me.role];
  app.innerHTML = `<div class="shell"><div id="drawer-backdrop" class="drawer-backdrop ${drawerOpen ? 'open' : ''}"></div><aside id="sidenav" class="${drawerOpen ? 'open' : ''}" aria-label="Menu principal"><div class="aside-head">${brand()}<button type="button" id="close-drawer" class="drawer-close" aria-label="Fechar menu">×</button></div><div class="company">${E(me.company || 'Administração Stokly')}</div><nav>${list
    .map(([k, v]) => `<button type="button" data-page="${k}" class="${page === k ? 'active' : ''}">${E(v)}</button>`)
    .join('')}</nav><div class="bottom"><small>STOKLY · ${admin() ? 'ADMINISTRAÇÃO' : owner() ? 'GESTÃO' : 'OPERAÇÕES'}</small></div></aside><main><div class="top"><div class="top-left"><button type="button" id="hamburger" class="hamburger" aria-label="Abrir menu" aria-controls="sidenav" aria-expanded="${String(drawerOpen)}"><span></span><span></span><span></span></button><small class="top-date">${E(today().split('-').reverse().join('/'))} · Moçambique</small></div><div class="row"><div class="profile"><strong>${E(me.name)}</strong><br><small>${admin() ? 'Super administrador' : owner() ? 'Patrão' : 'Funcionário'}</small></div><button type="button" id="logout" class="secondary small">Sair</button></div></div><div id="content" class="loading">A carregar…</div></main></div>`;

  $('#hamburger').onclick = () => setDrawer(!drawerOpen);
  $('#close-drawer').onclick = () => setDrawer(false);
  $('#drawer-backdrop').onclick = () => setDrawer(false);

  document.querySelectorAll('[data-page]').forEach((b) => {
    b.onclick = () => {
      page = b.dataset.page;
      setDrawer(false);
      render();
    };
  });
  $('#logout').onclick = async () => {
    try {
      await api('/logout', 'POST');
    } catch {}
    clearSessionState();
    loginView();
  };
}

async function boot() {
  const resetToken = new URLSearchParams(location.search).get('reset');
  if (resetToken) {
    resetView(resetToken);
    return;
  }
  try {
    signupEnabled = (await api('/config')).signup;
    me = await api('/me');
    idleSeconds = me.session_idle_seconds || 1800;
    startIdleWatch();
    page = me.expired ? 'subscription' : admin() ? 'companies' : 'dashboard';
    await render();
  } catch {
    clearSessionState();
    loginView();
  }
}

async function render() {
  if (!me) return;
  const token = ++seq;
  shell();
  const p = page;
  try {
    const html = await pages[p]();
    if (token !== seq || !me) return;
    const content = $('#content');
    content.className = '';
    content.innerHTML = html;
    bindSearch();
    content.querySelectorAll('[data-action]').forEach((b) => {
      b.onclick = () => doAction(b.dataset.action, b.dataset.id);
    });
    if (p === 'sales') bindSale();
    if (p === 'reports') bindReports();
    if (p === 'excel') bindExcel();
    if (p === 'movements') bindMovements();
  } catch (err) {
    if (token === seq && $('#content')) {
      $('#content').className = '';
      $('#content').innerHTML = `<div class="notice">${E(err.message)}</div>`;
    }
  }
}

const pages = {
  async dashboard() {
    const d = await api('/dashboard');
    const low = table(
      ['Artigo', 'Disponível', 'Mínimo'],
      (d.low_items || []).map((x) => [E(x.name), badge(qty(x.qty) + ' ' + x.unit, 'warn'), E(qty(x.min_qty) + ' ' + x.unit)])
    );
    const maxDaily = Math.max(1, ...(d.daily || []).map((z) => Number(z.revenue || 0)));
    return (
      head(
        owner() ? 'Visão geral' : 'O meu turno',
        owner() ? 'Acompanhe a saúde do seu negócio.' : 'Registe operações e consulte o stock.'
      ) +
      `<div class="grid">${metric('Artigos activos', d.n ?? 0)}${metric('Stock crítico', d.low ?? 0)}${
        owner()
          ? metric('Valor em stock', money(d.stock_value)) +
            metric('Vendas do mês', money(d.revenue)) +
            metric('Margem bruta', money((d.revenue || 0) - (d.cogs || 0)), 'Antes de despesas e impostos') +
            metric('Desperdícios do mês', money(d.waste))
          : metric('Minhas vendas hoje', d.my_sales ?? 0)
      }</div>` +
      (owner()
        ? card(
            'Vendas dos últimos 7 dias',
            (d.daily || []).length
              ? `<div class="barrows">${d.daily
                  .map(
                    (x) =>
                      `<div class="barrow"><span>${E(String(x.day || '').slice(5))}</span><div class="bartrack"><progress value="${Math.max(0, Number(x.revenue || 0))}" max="${maxDaily}"></progress></div><span>${E(money(x.revenue))}</span></div>`
                  )
                  .join('')}</div>`
              : '<p class="muted">Ainda não existem vendas neste período.</p>'
          )
        : '') +
      card('Artigos a repor', low) +
      card(
        'Validade: próximos 7 dias e expirados',
        table(
          ['Artigo', 'Quantidade', 'Validade'],
          (d.expiring || []).map((x) => [
            E(x.name),
            E(qty(x.qty) + ' ' + x.unit),
            badge(x.expiry, x.expiry < today() ? 'bad' : 'warn'),
          ])
        )
      ) +
      `<div class="actions">${action('Nova venda', 'go', 'sales', '')}${action('Consultar stock', 'go', 'items')}</div>`
    );
  },
  async items() {
    cache.items = await api('/items');
    return (
      head(
        'Stock',
        'Ingredientes, bebidas e materiais.',
        owner()
          ? action('Novo artigo', 'item', 'new', '') +
            action('Registar compra', 'move', 'purchase') +
            action('Contagem física', 'move', 'count')
          : ''
      ) +
      search() +
      card(
        'Inventário',
        table(
          ['Código', 'Artigo', 'Categoria', 'Stock', 'Mínimo', ...(owner() ? ['Custo unit.', 'Estado', 'Acções'] : [])],
          cache.items.map((x) => [
            E(x.sku),
            E(x.name),
            E(x.category || '—'),
            badge(qty(x.qty) + ' ' + x.unit, x.qty <= x.min_qty ? 'warn' : ''),
            E(qty(x.min_qty) + ' ' + x.unit),
            ...(owner()
              ? [
                  E(money(x.cost)),
                  badge(x.active ? 'Activo' : 'Arquivado', x.active ? '' : 'bad'),
                  `<div class="actions">${action('Editar', 'item', x.id)}${action(x.active ? 'Arquivar' : 'Activar', 'itemactive', x.id)}</div>`,
                ]
              : []),
          ])
        )
      )
    );
  },
  async products() {
    [cache.products, cache.items] = await Promise.all([api('/products'), api('/items')]);
    return (
      head('Produtos e receitas', 'Defina o que cada venda consome automaticamente.', action('Novo produto', 'product', 'new', '')) +
      search() +
      card(
        'Menu de venda',
        table(
          ['Produto', 'Preço', 'Custo estimado', 'Margem bruta', 'Ingredientes', 'Estado', 'Acções'],
          cache.products.map((x) => [
            E(x.name),
            E(money(x.price)),
            E(money(x.cost)),
            E(money(x.price - x.cost)),
            E((x.recipe || []).map((z) => `${z.name}: ${qty(z.qty)} ${z.unit}`).join(' · ')),
            badge(x.active ? 'Activo' : 'Arquivado', x.active ? '' : 'bad'),
            `<div class="actions">${action('Editar', 'product', x.id)}${action(x.active ? 'Arquivar' : 'Activar', 'productactive', x.id)}</div>`,
          ])
        )
      )
    );
  },
  async sales() {
    [cache.products, cache.sales] = await Promise.all([api('/products'), api('/sales')]);
    return (
      head('Vendas', 'Registe uma venda e desconte os ingredientes do stock.') +
      card(
        'Nova venda',
        `<form id="saleform"><div class="fields">${select(
          'Produto',
          'saleproduct',
          cache.products.filter((x) => x.active).map((x) => [x.id, x.name + ' · ' + money(x.price)])
        )}${field('Quantidade', 'saleqty', 'number', 1, 'min="1" max="10000" required')}</div><div class="formfoot"><button type="button" id="addcart" class="secondary">Adicionar à venda</button></div><div id="cart"></div><div id="carttotal" class="total">0,00 MT</div>${select(
          'Método de pagamento',
          'payment',
          ['Numerário', 'M-Pesa', 'e-Mola', 'Cartão', 'Transferência', 'Outro'].map((x) => [x, x])
        )}<div class="error" id="saleerror"></div><div class="formfoot"><button type="submit" id="confirmsale" class="large-action">Confirmar venda</button></div></form>`
      ) +
      card(
        owner() ? 'Histórico de vendas' : 'Minhas vendas',
        table(
          [
            'N.º',
            'Data',
            'Produtos',
            'Pagamento',
            'Total',
            ...(owner() ? ['Devolvido', 'Saldo', 'Margem bruta', 'Operador', 'Acções'] : []),
            'Estado',
          ],
          cache.sales.map((x) => [
            E('#' + x.id),
            E(localDate(x.created_at)),
            E(x.lines.map((z) => `${z.qty}× ${z.name}${z.returned_qty ? ' (' + z.returned_qty + ' devolvidos)' : ''}`).join(', ')),
            E(x.payment),
            E(money(x.total)),
            ...(owner()
              ? [
                  E(money(x.returned_total || 0)),
                  E(money(x.net_total)),
                  E(money(x.total - x.returned_total - (x.cost - x.returned_cost))),
                  E(x.operator),
                  `<div class="actions">${
                    !x.reversed && x.lines.some((z) => z.returned_qty < z.qty)
                      ? action('Devolver', 'return', x.id, 'secondary small')
                      : ''
                  }${
                    !x.reversed && x.lines.some((z) => z.returned_qty < z.qty)
                      ? action('Anular total', 'reverse', x.id, 'danger small')
                      : ''
                  }</div>`,
                ]
              : []),
            badge(
              x.reversed
                ? 'Anulada'
                : x.returned_total >= x.total
                ? 'Devolvida'
                : x.returned_total
                ? 'Parcialmente devolvida'
                : 'Registada',
              x.reversed ? 'bad' : ''
            ),
          ])
        )
      )
    );
  },
  async movements() {
    cache.moves = await api('/movements?page=1&page_size=200');
    return (
      head(
        'Movimentos de stock',
        owner() ? 'Histórico completo de entradas, saídas, devoluções e ajustes.' : 'Registe perdas e consulte as suas operações.',
        action('Registar desperdício', 'move', 'waste', '') +
          (owner() ? action('Compra', 'move', 'purchase') + action('Inventário', 'move', 'count') : '')
      ) +
      card(
        'Filtrar histórico',
        `<form id="movementfilter"><div class="fields">${field('De', 'start', 'date', first())}${field('Até', 'end', 'date', today())}${select(
          'Tipo',
          'kind',
          [
            ['', 'Todos'],
            ['opening', 'Stock inicial'],
            ['purchase', 'Compra'],
            ['sale', 'Venda'],
            ['waste', 'Desperdício'],
            ['count', 'Inventário'],
            ['return', 'Devolução'],
          ]
        )}</div><div class="formfoot"><button type="submit">Aplicar filtros</button><button type="button" id="movementclear" class="secondary">Limpar</button></div></form>`
      ) +
      `<div id="movementresult">${movementTable(cache.moves)}</div>`
    );
  },
  async suppliers() {
    cache.suppliers = await api('/suppliers');
    return (
      head('Fornecedores', 'Contactos e origem das compras.', action('Novo fornecedor', 'supplier', 'new', '')) +
      search() +
      card(
        'Fornecedores',
        table(
          ['Nome', 'Telefone', 'E-mail', 'Acções'],
          cache.suppliers.map((x) => [E(x.name), E(x.phone || '—'), E(x.email || '—'), action('Editar', 'supplier', x.id)])
        )
      )
    );
  },
  async reports() {
    return (
      head('Relatórios', 'Resultados do negócio em meticais.') +
      card(
        'Período',
        `<form id="reportform"><div class="fields">${field('De', 'start', 'date', first(), 'required')}${field('Até', 'end', 'date', today(), 'required')}</div><div class="formfoot"><button type="submit">Consultar</button></div></form>`
      ) +
      `<div id="reportresult"></div>`
    );
  },
  async excel() {
    return (
      head('Excel', 'Importe o seu Excel existente ou exporte os dados.') +
      card(
        'Importar artigos',
        `<p class="muted">Descarregue o modelo, preencha os dados e valide antes de importar. A pré-visualização identifica códigos repetidos, artigos existentes e linhas inválidas antes de gravar qualquer alteração.</p><div class="toolbar">${link('Descarregar modelo', '/excel/template')}</div><form id="importform"><div class="field"><label for="xlsx">Ficheiro XLSX (até 5 MB / 5.000 linhas)</label><input id="xlsx" type="file" accept=".xlsx" required></div><div class="error" id="importerror"></div><div id="importresult"></div><div class="formfoot"><button type="submit" id="preview">Validar ficheiro</button><button type="button" id="commit" disabled>Importar linhas válidas</button></div></form>`
      ) +
      card('Exportar', `<div class="actions">${link('Inventário actualizado', '/excel/inventory')}${action('Relatórios por período', 'go', 'reports')}</div>`)
    );
  },
  async staff() {
    cache.staff = await api('/staff');
    return (
      head('Funcionários', 'Crie acessos individuais. O plano inclui dois funcionários activos.', action('Novo funcionário', 'staff', 'new', '')) +
      card(
        'Acessos',
        table(
          ['Nome', 'E-mail', 'Estado', 'Acções'],
          cache.staff.map((x) => [
            E(x.name),
            E(x.email),
            badge(x.active ? 'Activo' : 'Desactivado', x.active ? '' : 'bad'),
            `<div class="actions">${action(x.active ? 'Desactivar' : 'Activar', 'staffactive', x.id)}${action('Repor senha', 'staffreset', x.id)}</div>`,
          ])
        )
      ) +
      card(
        'Permissões',
        '<p>Os funcionários podem registar vendas, consultar quantidades e registar desperdícios. Não podem consultar custos, margens, relatórios financeiros, fornecedores, Excel, subscrições ou gerir outros utilizadores.</p>'
      )
    );
  },
  async audit() {
    const d = await api('/audit');
    return (
      head('Actividade', 'Registo das operações e dos responsáveis.') +
      search() +
      card('Histórico', table(['Data', 'Operador', 'Acção', 'Detalhe'], d.map((x) => [E(localDate(x.created_at)), E(x.operator), E(x.action), E(x.detail)])))
    );
  },
  async subscription() {
    if (!owner()) return head('Subscrição', 'Acesso ao estabelecimento.') + card('Subscrição inactiva', '<p>Contacte o proprietário do estabelecimento.</p>');
    const d = await api('/subscription');
    const grace = d.grace_days_remaining >= 0 && d.days_remaining < 0;
    return (
      head('Subscrição', 'O seu plano Stokly.') +
      `<div class="grid">${metric('Mensalidade', money(d.price))}${metric('Estado', labels[d.status])}${metric('Válido até', d.until_date)}${metric(grace ? 'Dias de tolerância' : 'Dias até renovação', grace ? d.grace_days_remaining : d.days_remaining)}</div>` +
      (grace ? '<div class="notice warning">A subscrição terminou. Está no período de tolerância. O acesso será suspenso quando este período terminar.</div>' : '') +
      card('Renovação', '<p>O pagamento é confirmado pelo administrador Stokly. Envie o comprovativo e a referência do pagamento para renovar. A reactivação mantém todos os seus dados.</p>') +
      card('Pagamentos', table(['Data', 'Referência', 'Meses', 'Valor'], d.payments.map((x) => [E(localDate(x.created_at)), E(x.reference), E(x.months), E(money(x.amount))])))
    );
  },
  async settings() {
    return (
      head('Definições', 'Gerir a sua conta e segurança.') +
      card(
        'Perfil',
        `<p>${E(me.name)} · ${E(me.email)}</p><p class="muted">A sessão termina automaticamente após ${Math.round(idleSeconds / 60)} minutos sem actividade e, no máximo, após 12 horas.</p><div class="formfoot">${action('Alterar palavra-passe', 'password', '0')}${installPrompt ? action('Instalar Stokly', 'install', '0') : ''}</div><p class="muted">No iPhone/iPad: abra no Safari, toque em Partilhar e escolha Adicionar ao ecrã principal.</p>`
      ) +
      (owner() && !me.expired ? card('Empresa', `<p>${E(me.company)}</p><div class="formfoot">${action('Alterar nome', 'company', '0')}</div>`) : '')
    );
  },
  async companies() {
    cache.companies = await api('/admin/companies');
    return (
      head('Empresas', 'Gerir clientes e subscrições Stokly.', action('Nova empresa', 'admincompany', 'new', '')) +
      `<div class="grid">${metric('Empresas', cache.companies.length)}${metric('Pagantes activos', cache.companies.filter((x) => x.status === 'active' && x.until_date >= today()).length)}${metric('Receita recebida', money(cache.companies.reduce((s, x) => s + x.paid, 0)))}</div>` +
      search() +
      card(
        'Clientes',
        table(
          ['Empresa', 'Patrão', 'Estado', 'Válido até', 'Utilizadores', 'Total pago', 'Acções'],
          cache.companies.map((x) => [
            E(x.name),
            E(x.owner + ' · ' + x.email),
            badge(x.until_date < today() ? 'Expirado' : labels[x.status], x.status === 'suspended' || x.until_date < today() ? 'bad' : ''),
            E(x.until_date),
            E(x.users),
            E(money(x.paid)),
            `<div class="actions">${action('Pagamento', 'adminpayment', x.id)}${action('Estado', 'adminstatus', x.id)}${action('Repor senha', 'adminreset', x.id)}</div>`,
          ])
        )
      )
    );
  },
  async adminpayments() {
    const d = await api('/admin/payments');
    return head('Pagamentos', 'Histórico de mensalidades confirmadas.') + card('Recebimentos', table(['Data', 'Empresa', 'Referência', 'Meses', 'Valor'], d.map((x) => [E(localDate(x.created_at)), E(x.company), E(x.reference), E(x.months), E(money(x.amount))])));
  },
};

function bindSale() {
  const f = $('#saleform');
  const cart = new Map();
  let saleKey = crypto.randomUUID();
  const show = () => {
    $('#cart').innerHTML = Array.from(cart.entries())
      .map(([id, n]) => {
        const p = cache.products.find((x) => x.id === id);
        if (!p) return '';
        return `<div class="cartrow"><strong>${E(p.name)}</strong><span>${n} un.</span><span>${E(money(p.price * n))}</span><button type="button" class="danger small" data-remove="${id}" aria-label="Remover">×</button></div>`;
      })
      .join('');
    $('#carttotal').textContent = money(
      [...cart].reduce((s, [id, n]) => {
        const p = cache.products.find((x) => x.id === id);
        return s + (p ? p.price * n : 0);
      }, 0)
    );
    $('#confirmsale').disabled = !cart.size;
    $('#cart')
      .querySelectorAll('[data-remove]')
      .forEach((b) => {
        b.onclick = () => {
          cart.delete(+b.dataset.remove);
          show();
        };
      });
  };
  show();
  $('#addcart').onclick = () => {
    const id = +f.elements.saleproduct.value;
    const n = +f.elements.saleqty.value;
    if (!id || !Number.isInteger(n) || n <= 0 || n + (cart.get(id) || 0) > 10000) {
      $('#saleerror').textContent = 'Seleccione um produto e quantidade válida.';
      return;
    }
    $('#saleerror').textContent = '';
    cart.set(id, (cart.get(id) || 0) + n);
    show();
  };
  f.onsubmit = async (e) => {
    e.preventDefault();
    $('#confirmsale').disabled = true;
    try {
      const d = await api('/sales', 'POST', {
        lines: [...cart].map(([product_id, quantity]) => ({ product_id, quantity })),
        payment: f.elements.payment.value,
        idempotency_key: saleKey,
      });
      toast(d.duplicate ? 'Esta venda já tinha sido registada.' : 'Venda #' + d.id + ' registada.');
      saleKey = crypto.randomUUID();
      await render();
    } catch (err) {
      $('#saleerror').textContent = err.message;
      $('#confirmsale').disabled = false;
    }
  };
}

function bindMovements() {
  const f = $('#movementfilter');
  const target = $('#movementresult');
  if (!f || !target) return;
  let pageNo = 1;
  let lastCount = 0;
  async function load() {
    const q = new URLSearchParams(new FormData(f));
    q.set('page', pageNo);
    q.set('page_size', 200);
    try {
      const d = await api('/movements?' + q);
      lastCount = d.length;
      target.innerHTML =
        movementTable(d) +
        `<div class="formfoot"><button type="button" id="movprev" class="secondary" ${pageNo === 1 ? 'disabled' : ''}>Anterior</button><span class="muted">Página ${pageNo}</span><button type="button" id="movnext" ${lastCount < 200 ? 'disabled' : ''}>Seguinte</button></div>`;
      $('#movprev').onclick = () => {
        pageNo = Math.max(1, pageNo - 1);
        load();
      };
      $('#movnext').onclick = () => {
        pageNo++;
        load();
      };
    } catch (err) {
      target.textContent = err.message;
    }
  }
  f.onsubmit = (e) => {
    e.preventDefault();
    pageNo = 1;
    load();
  };
  $('#movementclear').onclick = () => {
    f.reset();
    pageNo = 1;
    load();
  };
}

function bindReports() {
  const f = $('#reportform');
  f.onsubmit = async (e) => {
    e.preventDefault();
    const q = new URLSearchParams(new FormData(f));
    const target = $('#reportresult');
    try {
      const d = await api('/reports?' + q);
      target.innerHTML =
        `<div class="grid">${metric('Vendas', d.sales_count)}${metric('Receita', money(d.revenue))}${metric('Custo vendido', money(d.cogs))}${metric('Margem bruta', money(d.margin))}${metric('Desperdício', money(d.waste))}${metric('Compras', money(d.purchases))}</div>` +
        `<div class="toolbar">${link('Exportar relatório', '/excel/report?' + q)}${link('Exportar movimentos', '/excel/movements?' + q)}</div>` +
        card('Produtos vendidos', table(['Produto', 'Quantidade', 'Receita', 'Margem'], d.products.map((x) => [E(x.name), E(x.quantity), E(money(x.revenue)), E(money(x.revenue - x.cost))]))) +
        card('Pagamentos', table(['Método', 'Total'], d.payments.map((x) => [E(x.payment), E(money(x.total))]))) +
        card('Consumo de ingredientes', table(['Artigo', 'Quantidade'], d.consumption.map((x) => [E(x.name), E(qty(x.quantity) + ' ' + x.unit)])));
    } catch (err) {
      target.textContent = err.message;
    }
  };
  f.requestSubmit();
}

function bindExcel() {
  const f = $('#importform');
  const file = $('#xlsx');
  const commit = $('#commit');
  let validated = null;
  file.onchange = () => {
    validated = null;
    commit.disabled = true;
    $('#importresult').textContent = '';
  };
  async function run(preview) {
    const b = new FormData();
    b.append('file', file.files[0]);
    commit.disabled = true;
    $('#preview').disabled = true;
    $('#importerror').textContent = '';
    try {
      const d = await api('/excel/import?preview=' + preview, 'POST', b);
      const rows = d.rows || [];
      $('#importresult').innerHTML =
        `<p>${d.created} novos · ${d.updated} actualizações · ${d.duplicates || 0} duplicados · ${d.invalid || 0} inválidos.</p>` +
        (rows.length
          ? table(
              ['Linha', 'Código', 'Artigo', 'Estado', 'Detalhe'],
              rows.map((x) => [
                E(x.line),
                E(x.sku),
                E(x.name),
                badge(x.status, x.status === 'inválido' || x.status === 'duplicado' ? 'bad' : x.status === 'actualizar' ? 'warn' : ''),
                E(x.message),
              ])
            )
          : '');
      validated = preview && !d.invalid && !d.duplicates && rows.length ? file.files[0] : null;
      commit.disabled = !validated;
      if (!preview) toast('Importação concluída.');
    } catch (err) {
      $('#importerror').textContent = err.message;
      validated = null;
    } finally {
      $('#preview').disabled = false;
    }
  }
  f.onsubmit = (e) => {
    e.preventDefault();
    if (file.files[0]) run(true);
  };
  commit.onclick = () => {
    if (validated === file.files[0]) run(false);
  };
}

const wrap = (s) => `<div class="fields">${s}</div>`;
const req = 'required';
const num = 'required min="0" step="0.001"';
const cash = 'required min="0" step="0.01"';

async function doAction(k, id) {
  id = id === 'new' || k === 'go' || k === 'move' ? id : Number(id);
  try {
    if (k === 'go') {
      page = id;
      return render();
    }
    if (k === 'item') {
      const x = (cache.items || []).find((z) => z.id === id) || {};
      return formDialog(
        id === 'new' ? 'Novo artigo' : 'Editar artigo',
        wrap(
          field('Código', 'sku', 'text', x.sku || '', req) +
            field('Nome', 'name', 'text', x.name || '', req) +
            field('Categoria', 'category', 'text', x.category || '') +
            select('Unidade', 'unit', ['un', 'kg', 'g', 'L', 'ml', 'cx', 'pct'].map((v) => [v, v]), x.unit || 'un') +
            field('Stock mínimo', 'minimum', 'number', (x.min_qty || 0) / 1000, num) +
            field('Custo por unidade (MT)', 'cost', 'number', (x.cost || 0) / 100, cash) +
            (id === 'new' ? field('Stock inicial', 'opening', 'number', 0, num) : '')
        ),
        (d) => api('/items' + (id === 'new' ? '' : '/' + id), id === 'new' ? 'POST' : 'PUT', d)
      );
    }
    if (k === 'itemactive' || k === 'productactive' || k === 'staffactive') {
      const type = k.replace('active', '');
      const key = type === 'staff' ? 'staff' : type + 's';
      const x = (cache[key] || []).find((z) => z.id === id);
      if (!x) return;
      if (confirm((x.active ? 'Desactivar/arquivar' : 'Activar') + ' este registo?')) {
        await api('/' + key + '/' + id, 'PATCH', { active: !x.active });
        toast('Estado actualizado.');
        render();
      }
      return;
    }
    if (k === 'product') {
      const x = (cache.products || []).find((z) => z.id === id) || {};
      return formDialog(
        id === 'new' ? 'Novo produto' : 'Editar produto',
        wrap(
          field('Nome de venda', 'name', 'text', x.name || '', req) +
            field('Preço (MT)', 'price', 'number', (x.price || 0) / 100, cash)
        ) +
          `<h3>Ingredientes por unidade vendida</h3><p class="muted">Pode escolher g ou kg, ml ou L. O Stokly converte automaticamente para a unidade base do artigo.</p><div id="recipe"></div><button id="addrecipe" type="button" class="secondary small">+ Ingrediente</button>`,
        (d, f) => {
          const recipe = [...f.querySelectorAll('.recipe-row')].map((r) => ({
            item_id: +r.querySelector('.recipe-item').value,
            quantity: r.querySelector('.recipe-quantity').value,
            unit: r.querySelector('.recipe-unit').value,
          }));
          return api('/products' + (id === 'new' ? '' : '/' + id), id === 'new' ? 'POST' : 'PUT', {
            name: d.name,
            price: d.price,
            recipe,
          });
        },
        () => {
          const unitsFor = (u) =>
            ({ kg: ['kg', 'g'], g: ['g', 'kg'], L: ['L', 'ml'], ml: ['ml', 'L'], un: ['un'], cx: ['cx'], pct: ['pct'] }[u] || [u]);
          const add = (v = {}) => {
            const r = document.createElement('div');
            r.className = 'recipe-row';
            r.innerHTML = `<select class="recipe-item" aria-label="Ingrediente" required>${(cache.items || [])
              .filter((i) => i.active || i.id === v.item_id)
              .map((i) => `<option value="${i.id}" ${i.id === v.item_id ? 'selected' : ''}>${E(i.name + ' (' + i.unit + ')')}</option>`)
              .join('')}</select><input class="recipe-quantity" aria-label="Quantidade por produto" type="number" min="0.001" step="0.001" value="${E((v.qty || 1000) / 1000)}" required><select class="recipe-unit" aria-label="Unidade da receita"></select><button type="button" class="danger small" aria-label="Remover">×</button>`;
            const update = () => {
              const it = (cache.items || []).find((i) => i.id === +r.querySelector('.recipe-item').value);
              const opts = unitsFor(it?.unit || 'un');
              r.querySelector('.recipe-unit').innerHTML = opts
                .map((u) => `<option value="${u}" ${u === (v.unit || it?.unit) ? 'selected' : ''}>${u}</option>`)
                .join('');
            };
            r.querySelector('.recipe-item').onchange = update;
            r.querySelector('button').onclick = () => r.remove();
            update();
            $('#recipe').append(r);
          };
          $('#addrecipe').onclick = () => add();
          (x.recipe || [{}]).forEach(add);
        }
      );
    }
    if (k === 'move') {
      const items = await api('/items');
      const suppliers = id === 'purchase' ? await api('/suppliers') : [];
      const unitMap = { kg: ['kg', 'g'], g: ['g', 'kg'], L: ['L', 'ml'], ml: ['ml', 'L'], un: ['un'], cx: ['cx'], pct: ['pct'] };
      const itemOpts = items.filter((x) => x.active);
      return formDialog(
        labels[id],
        wrap(
          select('Artigo', 'item_id', itemOpts.map((x) => [x.id, x.name + ' · ' + qty(x.qty) + ' ' + x.unit])) +
            select('Unidade da quantidade', 'unit', (unitMap[itemOpts[0]?.unit || 'un'] || ['un']).map((x) => [x, x]), itemOpts[0]?.unit || 'un') +
            field(id === 'count' ? 'Quantidade física' : 'Quantidade', 'quantity', 'number', '', num) +
            (id === 'purchase'
              ? field('Custo por unidade indicada (MT)', 'cost', 'number', '', cash) +
                select('Fornecedor', 'supplier_id', [['', 'Sem fornecedor'], ...suppliers.map((x) => [x.id, x.name])]) +
                field('Validade (opcional)', 'expiry', 'date', '')
              : '') +
            field('Motivo / referência', 'reason', 'text', '', req)
        ),
        (d) =>
          api('/movements', 'POST', {
            item_id: +d.item_id,
            kind: id,
            quantity: d.quantity,
            unit: d.unit,
            reason: d.reason,
            ...(id === 'purchase'
              ? { cost: d.cost, supplier_id: d.supplier_id ? +d.supplier_id : null, expiry: d.expiry || null }
              : {}),
          }),
        (f) => {
          const update = () => {
            const it = itemOpts.find((x) => x.id === +f.elements.item_id.value);
            const opts = unitMap[it?.unit || 'un'] || ['un'];
            const prev = f.elements.unit.value;
            f.elements.unit.innerHTML = opts.map((x) => `<option value="${x}">${x}</option>`).join('');
            f.elements.unit.value = opts.includes(prev) ? prev : it?.unit || opts[0];
          };
          f.elements.item_id.onchange = update;
          update();
        }
      );
    }
    if (k === 'reverse') {
      if (confirm('Anular a venda e devolver os ingredientes ao stock? Use apenas se a mercadoria realmente regressou ao stock.')) {
        await api('/sales/' + id + '/reverse', 'POST');
        toast('Venda anulada.');
        render();
      }
      return;
    }
    if (k === 'install') {
      if (installPrompt) {
        installPrompt.prompt();
        await installPrompt.userChoice;
        installPrompt = null;
        render();
      }
      return;
    }
    if (k === 'return') {
      const saleRow = (cache.sales || []).find((x) => x.id === id);
      if (!saleRow) return;
      const eligible = saleRow.lines.filter((x) => x.returned_qty < x.qty);
      const body =
        '<p class="muted">Não reponha alimentos preparados. Se activar a reposição, o Stokly cria novo lote sem data de validade; use apenas quando o produto regressar fechado e em condições de venda.</p>' +
        eligible
          .map(
            (x) =>
              `<div class="field"><label for="f-line_${x.id}">${E(x.name)} · vendido ${x.qty} · devolvido ${x.returned_qty} · disponível ${x.qty - x.returned_qty}</label><input id="f-line_${x.id}" type="number" name="line_${x.id}" min="0" max="${x.qty - x.returned_qty}" value="0" step="1"></div>`
          )
          .join('') +
        field('Motivo da devolução', 'reason', 'text', '', 'required') +
        '<div class="field full"><label><input type="checkbox" name="restock" value="true"> Produto devolvido em condições de venda; repor stock</label></div>';
      return formDialog('Devolver produtos', wrap(body), (d) => {
        const lines = eligible
          .map((x) => ({ sale_line_id: x.id, quantity: +d['line_' + x.id] }))
          .filter((x) => x.quantity > 0);
        if (!lines.length) throw new Error('Introduza pelo menos uma quantidade a devolver.');
        return api('/sales/' + id + '/return', 'POST', { lines, reason: d.reason, restock: d.restock === 'true' });
      });
    }
    if (k === 'supplier') {
      const x = (cache.suppliers || []).find((z) => z.id === id) || {};
      return formDialog(
        'Fornecedor',
        wrap(field('Nome', 'name', 'text', x.name || '', req) + field('Telefone', 'phone', 'tel', x.phone || '') + field('E-mail', 'email', 'email', x.email || '')),
        (d) => api('/suppliers' + (id === 'new' ? '' : '/' + id), id === 'new' ? 'POST' : 'PUT', d)
      );
    }
    if (k === 'staff') {
      return formDialog(
        'Novo funcionário',
        wrap(field('Nome', 'name', 'text', '', req) + field('E-mail', 'email', 'email', '', req) + field('Palavra-passe inicial', 'password', 'password', '', 'required minlength="10"')),
        (d) => api('/staff', 'POST', d)
      );
    }
    if (k === 'staffreset' || k === 'adminreset') {
      return formDialog(
        'Repor palavra-passe',
        wrap(field('Nova palavra-passe', 'password', 'password', '', 'required minlength="10"')),
        (d) => api((k === 'staffreset' ? '/staff/' : '/admin/companies/') + id + '/reset', 'POST', d)
      );
    }
    if (k === 'password') {
      return formDialog(
        'Alterar palavra-passe',
        wrap(field('Palavra-passe actual', 'current', 'password', '', req) + field('Nova palavra-passe', 'new', 'password', '', 'required minlength="10"')),
        (d) => api('/password', 'POST', d)
      );
    }
    if (k === 'company') {
      return formDialog('Nome da empresa', wrap(field('Nome', 'name', 'text', me.company, req)), async (d) => {
        await api('/company', 'PUT', d);
        me = await api('/me');
      });
    }
    if (k === 'admincompany') {
      return formDialog(
        'Nova empresa',
        wrap(
          field('Empresa', 'company', 'text', '', req) +
            field('Nome do patrão', 'name', 'text', '', req) +
            field('E-mail', 'email', 'email', '', req) +
            field('Palavra-passe', 'password', 'password', '', 'required minlength="10"')
        ),
        (d) => api('/admin/companies', 'POST', d)
      );
    }
    if (k === 'adminstatus') {
      const co = (cache.companies || []).find((x) => x.id === id);
      return formDialog(
        'Estado da subscrição',
        wrap(select('Estado', 'status', Object.entries({ trial: 'Experimental', active: 'Activo', suspended: 'Suspenso' }), co?.status || 'active')),
        (d) => api('/admin/companies/' + id, 'PATCH', d)
      );
    }
    if (k === 'adminpayment') {
      return formDialog(
        'Confirmar pagamento',
        wrap(field('Meses', 'months', 'number', 1, 'required min="1" max="24"') + field('Valor (MT)', 'amount', 'number', 1000, cash) + field('Referência do comprovativo', 'reference', 'text', '', req)),
        (d) => api('/admin/companies/' + id + '/payment', 'POST', { ...d, months: +d.months }),
        (f) => {
          f.elements.months.oninput = () => {
            f.elements.amount.value = +f.elements.months.value * 1000;
          };
        }
      );
    }
  } catch (err) {
    toast(err.message);
  }
}

window.addEventListener('beforeinstallprompt', (e) => {
  e.preventDefault();
  installPrompt = e;
});
if ('serviceWorker' in navigator) {
  navigator.serviceWorker.register('/sw.js').catch(() => {});
}
boot();