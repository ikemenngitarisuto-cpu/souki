// 右に開く：大きい絵、くわしいこと、同じ束の絵
import {$, api, esc, img, itsu, kazu, small, toast} from './dougu.js';
import {D, cardOf, komaNow, list, roll, seen, slides} from './ichiran.js';

let now = null;                                                         // {id: 束, d: 中身, l: 見せる絵, at: 何枚目}
const FILM = 400;                                                       // 下の列に一度に並べる数（多い束は、近くの分だけ）
export const isOpen = () => now !== null;

export function shut(quiet = false) {
  if (!now) return;
  if (!quiet && $('#open').classList.contains('wide')) return wide();
  const c = quiet ? null : document.querySelector('.card.now');
  now = null; $('#open').hidden = true; $('#open').innerHTML = '';
  document.body.classList.remove('opened');
  if (c) {
    c.classList.remove('now'); c.focus({preventScroll: true});
    const y = c.getBoundingClientRect();                                // 列の数が変わって見えなくなったら、見える所まで動かす
    if (y.top < $('header').offsetHeight || y.bottom > innerHeight) c.scrollIntoView({block: 'center'});
  }
}
const wide = () => $('#open').classList.toggle('wide');

function names(i) {
  const n = k => esc(D.name[k[0]]), sure = i.kids.filter(k => k[1]), maybe = i.kids.filter(k => !k[1]);
  return [sure.map(n).join('・'), maybe.length ? 'たぶん ' + maybe.map(n).join('・') : ''].filter(Boolean).join('、') || 'だれか（未定）';
}

export async function open(id, image) {
  let d;
  try { d = await roll(id); } catch (e) { return toast(e.message); }
  const l = seen(d), first = !now;
  now = {id, d, l, at: Math.max(0, l.findIndex(i => i.id === image))};
  const o = $('#open');
  if (first) { o.classList.remove('wide'); o.hidden = false; document.body.classList.add('opened'); }
  document.querySelectorAll('.card.now').forEach(c => c.classList.remove('now'));
  const c = cardOf(id);
  if (c) { c.classList.add('now'); c.scrollIntoView({block: first ? 'center' : 'nearest'}); }
  o.innerHTML = `<button class="x" data-act="shut" aria-label="閉じる">×</button><div class="big"><div class="frame" data-act="wide" title="押すと、画面いっぱいになります"><img alt=""></div>`
    + (l.length > 1 ? '<button class="nav p" data-step="-1" aria-label="前の絵">‹</button><button class="nav f" data-step="1" aria-label="次の絵">›</button>' : '')
    + `</div><div class="info"></div><div class="strip"><span>同じ束の絵<small></small></span><button class="slide" data-film="-1" aria-label="左へ">‹</button><div class="film"></div><button class="slide" data-film="1" aria-label="右へ">›</button></div>`;
  if (first) o.focus({preventScroll: true});
  film(); show();
}

function film() {
  const from = Math.max(0, Math.min(now.at - FILM / 2, now.l.length - FILM)), part = now.l.slice(from, from + FILM), rest = now.l.length - from - part.length;
  now.from = from; now.to = from + part.length;
  $('.film').innerHTML = (from ? `<span class="cut">前に ${kazu(from)}枚</span>` : '')
    + part.map((i, k) => `<button data-at="${from + k}" aria-label="${from + k + 1}枚目">${img(i.id, i.v, i.at)}</button>`).join('') + (rest ? `<span class="cut">あと ${kazu(rest)}枚</span>` : '');
  slides($('.film'), document.querySelectorAll('[data-film]'));
}

function show() {
  if (now.at < now.from || now.at >= now.to) film();
  const {d, l, at} = now, i = l[at], o = $('#open'), f = $('.frame'), big = f.querySelector('img');
  f.style.backgroundImage = `url("${small(i.id, i.v)}")`;
  big.classList.remove('ok');
  big.onload = () => big.classList.add('ok');
  big.onerror = () => { if (now && now.l[now.at] === i) toast('元の絵が見つかりません。小さい絵だけを出しています。'); };
  big.src = `/e/${i.id}?v=${i.v}`;
  for (const n of [l[at + 1], l[at - 1]]) if (n) new Image().src = `/e/${n.id}?v=${n.v}`;
  o.querySelectorAll('.film button').forEach(b => b.setAttribute('aria-pressed', +b.dataset.at === at));
  const me = o.querySelector('.film [aria-pressed=true]'), film_ = $('.film');
  if (me) film_.scrollLeft = me.offsetLeft - film_.offsetLeft - film_.clientWidth / 2 + 40;
  $('.strip small').textContent = `${kazu(at + 1)} / ${kazu(l.length)}枚`;
  const hidden = d.images.length - l.length, why = [...new Set(i.kids.map(k => k[2]))].filter(Boolean).join('。');
  const from = d.src === 1 ? `夜鍋工房（${i.yo ? '合格' : '落選'}${i.mark ? `・${i.mark}` : ''}）` : 'ComfyUI';
  $('.info').innerHTML = `<h3>${names(i)}${i.love ? ' <span style="color:var(--lamp)" title="好きな絵">★</span>' : ''}</h3><p class="why">${esc(why)}</p>`
    + `<dl><dt>いつ</dt><dd>${itsu(i.t)}</dd><dt>どこから</dt><dd>${from}</dd><dt>束</dt><dd>${kazu(at + 1)} / ${kazu(l.length)}枚目${hidden ? `（ほかに隠した絵 ${kazu(hidden)}枚）` : ''}</dd>`
    + `<dt>大きさ</dt><dd>${i.w} × ${i.h}</dd></dl><div id="more"></div><div class="do"><button data-act="folder">フォルダで見る</button><button data-act="copy">文章を写す</button></div>`
    + `<details${localStorage.bun === '1' ? ' open' : ''}><summary>文章</summary><p>${esc(d.positive || '（文章はありません）')}</p>${d.negative ? `<h4>入れたくないもの</h4><p>${esc(d.negative)}</p>` : ''}</details>`;
  $('.info details').ontoggle = e => { localStorage.bun = e.target.open ? '1' : '0'; };
  clearTimeout(now.wait); now.wait = setTimeout(() => more(i), 120);      // 続けて送っている間は、くわしいことを取りに行かない
}

async function more(i) {
  let k;
  try { k = await api(`kuwashiku?id=${i.id}`); } catch { return; }
  if (!now || now.l[now.at] !== i) return;
  const file = p => esc(String(p).split(/[\\/]/).pop().replace(/\.(safetensors|ckpt|gguf|sft)$/, ''));
  const rows = [['モデル', k.model && file(k.model)], ['LoRA', (k.loras || []).map(l => file(l[0]) + (l[1] === null ? '' : `（${l[1]}）`)).join('<br>')], ['SEED', k.seed && esc(k.seed)],
    ['条件', [k.steps && `${k.steps}回`, k.cfg && `CFG ${k.cfg}`, k.sampler, k.scheduler].filter(Boolean).map(esc).join('・')], ['ファイル', esc(k.rel.split('/').pop())]];
  $('#more').innerHTML = `<dl style="margin-top:-13px">${rows.filter(r => r[1]).map(r => `<dt>${r[0]}</dt><dd>${r[1]}</dd>`).join('')}</dl>`;
}

const step = n => { now.at = (now.at + n + now.l.length) % now.l.length; show(); };
function next(n) {                                                      // となりの束へ
  const i = list.findIndex(r => r[0] === now.id), r = list[i + n];
  if (i >= 0 && r) open(r[0], r[4]);                                    // 表紙から
}

export function click(b) {
  const a = b.dataset;
  if (a.step) step(+a.step);
  else if (a.at) { now.at = +a.at; show(); }
  else if (a.film) $('.film').scrollBy({left: a.film * $('.film').clientWidth * .8, behavior: 'smooth'});
  else if (a.act === 'shut') { $('#open').classList.remove('wide'); shut(); }
  else if (a.act === 'wide') wide();
  else if (a.act === 'folder') api('folder', {id: now.l[now.at].id}).catch(e => toast(e.message));
  else if (a.act === 'copy') navigator.clipboard.writeText(now.d.positive || '').then(() => toast('文章を写しました。')).catch(() => toast('写せませんでした。下の「文章」から選んで写してください。'));
}

export function key(e) {
  const go = {ArrowRight: () => next(1), ArrowLeft: () => next(-1), ArrowDown: () => step(1), ArrowUp: () => step(-1), Escape: () => shut(), ' ': wide}[e.key];
  if (!now || !go || (e.key === ' ' && e.target.closest('button,summary'))) return;
  e.preventDefault(); go();
}
// いまの束がまだあれば、新しい中身で開き直す
export const refresh = () => { if (now) { const i = now.l[now.at].id, id = now.id; if (D.rolls.some(r => r[0] === id)) open(id, i); else shut(); } };
export const openCard = c => open(+c.dataset.roll, komaNow(+c.dataset.roll));
