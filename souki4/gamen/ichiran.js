// 一覧：子の列、しぼり込み、時期の棒、束のカード（マウスを横に動かすとめくれる）
import {$, api, esc, face, hi, hiName, img, jikoku, kazu, small, tsuki, tsukiName} from './dougu.js';

export const D = {rolls: [], kids: [], name: {}};                       // サーバから来た中身
export const F = {kid: null, month: null, love: false, maybe: true, hidden: false, sort: 'new'};      // いまのしぼり込み
const [ID, T, N, NALL, COVER, V, LOVE, SRC, PX, PY, KIDS] = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10];
const PAGE = 60, KOMA = 12;
const narrow = () => F.kid !== null || F.month || F.love;
export let list = [];                                                   // いま並んでいる束
let shown = 0, lastKey = null, grid = null;

const ofKid = r => r[KIDS].find(k => k[0] === F.kid);                      // [子, 枚数, 決まり, 隠した絵も入れた枚数]
const all = k => F.hidden ? k[3] : k[1];
// その束の、いまの条件で数える枚数。0 なら出さない
function count(r) {
  if (F.kid !== null) { const k = ofKid(r); return k ? (F.maybe ? all(k) : k[2]) : 0; }
  if (F.hidden) return r[NALL];
  if (F.maybe || !r[KIDS].length || r[KIDS].some(k => k[2])) return r[N];
  return 0;
}
const pass = (r, month = F.month) => (!month || tsuki(r[T]) === month) && (!F.love || r[LOVE] > 0) && count(r) > 0;
const sum = l => l.reduce((a, r) => a + count(r), 0);

export function setData(d) {
  D.rolls = d.rolls; D.kids = d.kids; D.name = Object.fromEntries(d.kids.map(k => [k.id, k.name]));
  if (F.kid !== null && !(F.kid in D.name)) F.kid = null;
}

// 中身が入りきっているときは、左右のボタンを出さない
export function slides(box, buttons) {
  buttons.forEach(b => { b.hidden = true; });
  const over = box.scrollWidth > box.clientWidth + 2;
  buttons.forEach(b => { b.hidden = !over; });
}
// 上の段を1行に収める。入りきらないときは、古い月 → 月ぜんぶ → 見回りの時刻 → 並び順 の順に隠し、それでもだめなら折り返す
export function fit() {
  const bar = $('.bar'), over = () => bar.scrollWidth > bar.clientWidth + 1;
  const hide = [...[...$('#months').children].slice(0, -3), $('#months'), $('#state'), ...document.querySelectorAll('#tools [data-act=sort],#tools .gap')];
  bar.classList.remove('wrap'); bar.querySelectorAll('.tight').forEach(e => e.classList.remove('tight'));
  for (const e of hide) { if (!over()) return; e.classList.add('tight'); }
  bar.classList.toggle('wrap', over());
}
export const kidSlides = () => slides($('#kids'), document.querySelectorAll('[data-kidslide]'));

function drawKids() {
  const every = D.rolls.reduce((a, r) => a + r[N], 0);
  $('#kids').innerHTML = `<button class="kid" data-kid="" aria-pressed="${F.kid === null}"><i class="face">全部</i><span>みんな<small>${kazu(every)}枚</small></span></button>`
    + D.kids.filter(k => k.n).map(k => `<button class="kid" data-kid="${k.id}" aria-pressed="${F.kid === k.id}">${face(k.kao)}<span>${esc(k.name)}<small>${kazu(F.maybe ? k.n : k.sure)}枚</small></span></button>`).join('');
  kidSlides();
}

function drawTools() {
  const c = (act, v, text, on, more = '') => `<button class="chip ${more}" data-act="${act}" data-v="${v}" aria-pressed="${on}">${text}</button>`;
  $('#tools').innerHTML = [['new', '新しい順'], ['old', '古い順'], ['random', 'ランダム']].map(([v, t]) => c('sort', v, t, F.sort === v)).join('') + '<i class="gap"></i>'
    + c('love', '', '★ 好き', F.love) + c('maybe', '', `${F.maybe ? '✓ ' : ''}「たぶん」の絵も出す`, F.maybe, 'mild')
    + c('hidden', '', `${F.hidden ? '✓ ' : ''}隠した絵も出す`, F.hidden, 'mild');
  $('[data-act=hidden]').title = '夜鍋の落選と、× を付けた絵です';
}

function drawMonths() {
  const by = new Map();
  for (const r of D.rolls) if (pass(r, null)) by.set(tsuki(r[T]), (by.get(tsuki(r[T])) || 0) + count(r));
  const keys = [...by.keys()].sort((a, b) => a - b).slice(-14), max = Math.max(1, ...keys.map(k => by.get(k)));
  $('#months').innerHTML = keys.map((k, i) => `<button data-month="${k}" aria-pressed="${F.month === k}" title="${tsukiName(k)}　${kazu(by.get(k))}枚"><i style="height:${4 + Math.round(34 * Math.sqrt(by.get(k) / max))}px"></i>${k % 100}月<small>${i === 0 || k % 100 === 1 ? Math.floor(k / 100) : ''}</small></button>`).join('');
}

function who(r) {
  const kids = r[KIDS].filter(all), top = kids.slice(0, 3), more = kids.length > 3 ? ' ほか' : '';
  const sure = top.filter(k => k[2]), maybe = top.filter(k => !k[2]);
  return (sure.length ? `<b>${sure.map(k => esc(D.name[k[0]])).join('・')}</b>` : '') + (maybe.length ? `<b class="maybe">たぶん ${maybe.map(k => esc(D.name[k[0]])).join('・')}</b>` : '') + more;
}

function card(r) {
  const n = F.hidden ? r[NALL] : r[N] || r[NALL], d = new Date(r[T] * 1000);
  const when = narrow() || F.sort === 'random' ? `${tsukiName(tsuki(r[T]))}${d.getDate()}日` : jikoku(r[T]);
  return `<button class="card${n > 1 ? ' many' : ''}${r[N] ? '' : ' off'}" data-roll="${r[ID]}"><div class="pic">${img(r[COVER], r[V], [r[PX], r[PY]])}`
    + (n > 1 ? `<span class="scrub">${'<i></i>'.repeat(Math.min(KOMA, n))}</span><span class="n">${kazu(n)}枚</span>` : '')
    + (r[LOVE] ? '<span class="love" title="この束に、好きな絵があります">★</span>' : '') + `</div><div class="cap">${who(r)}<time>${when}</time></div></button>`;
}

const groupKey = r => F.sort === 'random' ? 'ランダム' : narrow() ? String(tsuki(r[T])) : `${+hi(r[T], r[SRC] === 1)}/${r[SRC]}`;
function groupHead(key) {
  const l = list.filter(r => groupKey(r) === key), [k, src] = key.split('/');
  const name = F.sort === 'random' ? 'ランダム' : narrow() ? tsukiName(+k) : hiName(new Date(+k), src === '1');
  return `<h2>${name}<small>${src === '1' ? (F.hidden ? '夜鍋の絵　' : '夜鍋で合格　') : ''}${kazu(l.length)}束・${kazu(sum(l))}枚</small></h2>`;
}

function addPage() {
  const main = $('#main'), end = Math.min(list.length, shown + PAGE);
  for (; shown < end; shown++) {
    const key = groupKey(list[shown]);
    if (key !== lastKey) {
      main.lastElementChild.insertAdjacentHTML('beforebegin', groupHead(key) + '<div class="grid"></div>');
      grid = main.lastElementChild.previousElementSibling; lastKey = key;
    }
    grid.insertAdjacentHTML('beforeend', card(list[shown]));
  }
  main.lastElementChild.hidden = shown >= list.length;
}
const eye = new IntersectionObserver(e => { if (e.some(x => x.isIntersecting) && shown < list.length) { addPage(); again(); } }, {rootMargin: '1400px'});
// その束のカード。まだ並べていなければ、そこまで並べる
export function cardOf(id) {
  const find = () => document.querySelector(`.card[data-roll="${id}"]`);
  let c = find();
  if (!c && list.some(r => r[ID] === id)) while (!c && shown < list.length) { addPage(); c = find(); }
  return c;
}
function again() { const m = $('#main .more'); if (m) { eye.unobserve(m); eye.observe(m); } }      // 1回で画面がうまらないときも、続けて足す

export function draw(keep = false) {
  const y = scrollY, had = shown;
  list = D.rolls.filter(r => pass(r));
  if (F.sort === 'old') list.reverse();
  // 夜の絵と昼の絵が同じ日付でまざっても、まとまりが分かれないように、日ごとに寄せる
  if (!narrow() && F.sort !== 'random') {
    const first = new Map(); list.forEach((r, i) => { const k = groupKey(r); if (!first.has(k)) first.set(k, i); });
    list = list.map((r, i) => [first.get(groupKey(r)), i, r]).sort((a, b) => a[0] - b[0] || a[1] - b[1]).map(x => x[2]);
  }
  if (F.sort === 'random') for (let i = list.length - 1; i > 0; i--) { const j = Math.floor(Math.random() * (i + 1)); [list[i], list[j]] = [list[j], list[i]]; }
  shown = 0; lastKey = null;
  drawKids(); drawTools(); drawMonths(); fit();
  $('#main').innerHTML = list.length ? '<div class="more"></div>' : '<p class="none">この条件の絵はありません。上のボタンを1つ外してみてください。</p>';
  if (list.length) { do addPage(); while (keep && shown < had && shown < list.length); again(); }
  scrollTo(0, keep ? y : 0);
}

// ---- 束の中身（開くとき・めくるとき）。最近の分だけ覚えておく
const cache = new Map();
export function roll(id) {
  if (!cache.has(id)) {
    if (cache.size > 80) cache.delete(cache.keys().next().value);
    const p = api(`taba?id=${id}`); cache.set(id, p); p.catch(() => cache.delete(id));
  }
  return cache.get(id);
}
export const forget = () => cache.clear();
export const seen = d => { const l = d.images.filter(i => F.hidden || !i.hide); return l.length ? l : d.images; };
export const koma = l => l.length <= KOMA ? l : Array.from({length: KOMA}, (_, i) => l[Math.round(i * (l.length - 1) / (KOMA - 1))]);

// ---- めくる
let on = null, rest;
// マウスが止まったら、押されそうな絵の元の大きさを、先に取っておく
function ready(i) { clearTimeout(rest); if (i) rest = setTimeout(() => { new Image().src = `/e/${i.id}?v=${i.v}`; }, 120); }
function put(c, i, at, k) {
  const p = c.querySelector('img');
  p.src = small(i.id ?? i[COVER], i.v ?? i[V]); p.style.objectPosition = `${at[0]}% ${at[1]}%`; p.classList.remove('bad');
  c.querySelectorAll('.scrub i').forEach((x, j) => x.classList.toggle('on', j === k));
}
function leave() {
  ready(null);
  if (!on) return;
  const r = D.rolls.find(x => x[ID] === on.id);
  if (r && on.k !== null) put(on.card, r, [r[PX], r[PY]], -1);
  on = null;
}
export function mekuru(e) {
  const c = e.target.closest ? e.target.closest('.card.many') : null;
  if (!c || !e.target.closest('.pic')) return leave();
  const id = +c.dataset.roll, box = c.getBoundingClientRect(), ratio = Math.min(.999, Math.max(0, (e.clientX - box.left) / box.width));
  if (!on || on.card !== c) {
    leave(); const me = on = {id, card: c, k: null, l: null, ratio};
    roll(id).then(d => { me.l = koma(seen(d)); me.l.forEach(i => { new Image().src = small(i.id, i.v); }); if (on === me) step(); }).catch(() => {});
  }
  on.ratio = ratio; step();
}
function step() {
  if (!on || !on.l) return;
  const k = Math.floor(on.ratio * on.l.length);
  if (k !== on.k) { on.k = k; put(on.card, on.l[k], on.l[k].at, k); ready(on.l[k]); }
}
// 押したときに開く絵：めくって見えている絵か、表紙
export const komaNow = id => on && on.id === id && on.k !== null ? on.l[on.k].id : D.rolls.find(r => r[ID] === id)?.[COVER];
