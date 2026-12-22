// 新しい想起の画面。はじめ・知らせ・押したとき
import {$, api, jikoku, kazu, toast} from './dougu.js';
import {F, draw, fit, forget, kidSlides, mekuru, setData} from './ichiran.js';
import * as H from './hiraku.js';

let rev = 0, trial = false, loading = false, geom = '', hikkoshi = false, lost = '';

async function load(keep) {                                             // 一覧を取り直す
  if (loading) return;
  loading = true;
  try {
    const d = await api('narabi');
    setData(d); forget(); rev = d.rev; $('#fresh').hidden = true;
    draw(keep); H.refresh();
  } catch (e) { toast(e.message); } finally { loading = false; }
}

function moving(s) {                                                    // はじめての引っ越しのあいだ
  const p = s.total ? s.done / s.total : 0, own = /フォルダ|新しい絵/.test(s.what);
  $('#main').innerHTML = `<div class="move"><h2>${own ? '絵を台帳に入れています' : 'いまの想起から、引っ越しています'}</h2><p>はじめの1回だけです。${own ? '元の絵' : 'いまの想起の台帳'}は読むだけで、書き込みません。</p>`
    + `<progress max="1" ${s.total ? `value="${p}"` : ''}></progress><p>${s.what}${s.total ? `　${kazu(s.done)} / ${kazu(s.total)}` : ''}</p></div>`;
  hikkoshi = hikkoshi || !own;
}

function matched(m) {                                                   // 引っ越しの照らし合わせを、読める文に
  const all = Object.entries(m['照合'] || {}), bad = all.filter(([, v]) => v[0] !== v[1]), n = ([k, v]) => `${k} ${kazu(v[0])}`;
  return bad.length ? `いまの想起と、数が合わない所があります：${bad.map(b => `${n(b)} のうち ${kazu(b[1][1])}`).join('、')}` : `いまの想起の ${all.map(n).join('・')} が、全部そろっています。`;
}
function note(m) {
  const t = $('#note'), text = matched(m);
  t.firstElementChild.textContent = `引っ越しが終わりました。${text}`;
  t.classList.toggle('bad', text.includes('合わない')); t.hidden = false;
}

function state(s) {
  if (s.trial !== trial) { trial = s.trial; $('#trial').hidden = !trial; document.title = (trial ? '【試す版】' : '') + '新しい想起'; }
  const was = $('#state').textContent.length;
  $('#state').textContent = s.what ? `${s.what}${s.total ? `　${kazu(s.done)} / ${kazu(s.total)}` : ''}` : s.last ? `${kazu(s.images)}枚・${jikoku(s.last)} に見ました` : '';
  if ($('#state').textContent.length !== was) fit();
  const gone = (s.result['見えない置き場'] || []).join('、');
  $('#state').title = [s.moved && matched(s.moved), gone && `見えない置き場：${gone}`].filter(Boolean).join('\n');
  if (s.error && s.error !== state.error) toast(s.error);
  else if (gone && gone !== lost) toast(`絵の置き場が見えません：${gone}　記録はそのまま残しています。`);
  state.error = s.error; lost = gone;
  if (!s.rolls && s.what) return moving(s);                             // 並べる物がまだ無い
  if (hikkoshi && s.moved && !s.what) { hikkoshi = false; note(s.moved); }
  if (rev === 0) return load(false);
  if (s.rev !== rev) {                                                  // 新しい絵が入った。見ている途中なら、押したときに替える
    if (scrollY < 40 && !H.isOpen()) return load(true);
    $('#fresh').textContent = '新しい絵が入りました。押すと並べ直します'; $('#fresh').hidden = false;
  }
}

async function ping(back = false) {
  const g = {x: screenX, y: screenY, w: outerWidth, h: outerHeight}, b = {back};
  if (!document.hidden && JSON.stringify(g) !== geom && g.x > -9000) { geom = JSON.stringify(g); b.window = g; }
  try { const s = await api('ping', b); state(s); return s; } catch { $('#state').textContent = '想起が止まっています。窓を閉じて、開き直してください。'; return null; }
}
(async function beat() {
  const s = await ping();
  setTimeout(beat, s && (s.what || rev === 0) ? 1000 : 5000);
})();
document.addEventListener('visibilitychange', () => { if (!document.hidden) ping(true); });
addEventListener('focus', () => ping(true));
new ResizeObserver(() => { fit(); kidSlides(); }).observe($('.bar'));
addEventListener('pagehide', () => navigator.sendBeacon('/api/bye', new Blob(['{}'], {type: 'application/json'})));

const set = o => {
  const d = document.activeElement?.dataset || {}, k = ['kid', 'month', 'act'].find(n => n in d);      // 並べ直しても、押したボタンに居続ける
  Object.assign(F, o); H.shut(true); draw();
  if (k) document.querySelector(`[data-${k}="${d[k]}"]${d.v ? `[data-v="${d.v}"]` : ''}`)?.focus({preventScroll: true});
};
document.addEventListener('click', e => {
  const b = e.target.closest('button,[data-act]');
  if (!b) return;
  const d = b.dataset;
  if ('note' in d) { $('#note').hidden = true; return; }
  if (b.closest('#open')) return H.click(b);
  if (d.roll) return H.openCard(b);
  if ('kid' in d) { const v = d.kid === '' ? null : +d.kid; set({kid: F.kid === v ? null : v, month: null}); }
  else if (d.month) set({month: F.month === +d.month ? null : +d.month});
  else if (d.act === 'sort') set({sort: d.v});
  else if (d.act) set({[d.act]: !F[d.act]});
  else if (d.kidslide) $('#kids').scrollBy({left: d.kidslide * $('#kids').clientWidth * .7, behavior: 'smooth'});
  else if (b.id === 'reload') { api('mimawari', {}).then(() => ping()).catch(x => toast(x.message)); }
  else if (b.id === 'fresh') load(false);
});
document.addEventListener('pointermove', mekuru, {passive: true});
document.addEventListener('keydown', H.key);
document.addEventListener('error', e => { if (e.target.tagName === 'IMG' && !e.target.closest('.frame')) e.target.classList.add('bad'); }, true);
