// 小さな道具：文字の守り、サーバとのやりとり、日にちの言い方、絵の置き方
export const $ = q => document.querySelector(q);
export const esc = t => String(t ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
export const kazu = n => Number(n).toLocaleString('ja-JP');

export async function api(name, body) {
  const r = await fetch('/api/' + name, body === undefined ? {} : {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body)});
  const d = await r.json();
  if (d && d.error) throw new Error(d.error);
  return d;
}

let hide;
export function toast(text) {
  const t = $('#toast');
  t.textContent = text; t.hidden = false;
  clearTimeout(hide); hide = setTimeout(() => { t.hidden = true; }, 6000);
}

const DAY = 86400000, YOUBI = '日月火水木金土';
const day0 = d => new Date(d.getFullYear(), d.getMonth(), d.getDate());
const two = n => String(n).padStart(2, '0');
export const jikoku = t => { const d = new Date(t * 1000); return `${d.getHours()}:${two(d.getMinutes())}`; };

// その絵の「日」。夜鍋の絵は、昼の12時までを前の日の夜とみなす
export const hi = (t, yoru) => day0(new Date(t * 1000 - (yoru ? DAY / 2 : 0)));
export function hiName(d, yoru, now = new Date()) {
  const ago = Math.round((day0(now) - d) / DAY), year = d.getFullYear() === now.getFullYear() ? '' : `${d.getFullYear()}年`;
  const name = ago === 0 ? '今日' : ago === 1 ? 'きのう' : `${year}${d.getMonth() + 1}月${d.getDate()}日`;
  return name + (yoru ? 'の夜' : ago > 1 ? `（${YOUBI[d.getDay()]}）` : '');
}
export const tsuki = t => { const d = new Date(t * 1000); return d.getFullYear() * 100 + d.getMonth() + 1; };
export const tsukiName = m => { const y = Math.floor(m / 100); return (y === new Date().getFullYear() ? '' : `${y}年`) + `${m % 100}月`; };
export function itsu(t) {
  const d = new Date(t * 1000);
  return `${hiName(day0(d), false)} ${jikoku(t)}`;
}

export const small = (id, v) => `/t/${id}?v=${v}`;
export const img = (id, v, at, lazy = true) => `<img src="${small(id, v)}" alt="" draggable="false"${lazy ? ' loading="lazy"' : ''} decoding="async" style="object-position:${at[0]}% ${at[1]}%">`;

// 丸い枠に、顔のところだけを出す
export function face(k, size = 58) {
  if (!k) return '<i class="face">？</i>';
  const w = (k.x2 - k.x1) * k.w, h = (k.y2 - k.y1) * k.h, s = size / Math.max(w, h, 1) * 0.98;
  const x = size / 2 - (k.x1 + k.x2) / 2 * k.w * s, y = size / 2 - (k.y1 + k.y2) / 2 * k.h * s;
  return `<i class="face"><img src="${small(k.image, k.v)}" alt="" style="width:${(k.w * s).toFixed(1)}px;height:${(k.h * s).toFixed(1)}px;left:${x.toFixed(1)}px;top:${y.toFixed(1)}px"></i>`;
}
