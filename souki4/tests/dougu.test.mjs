// 画面の小さな道具（gamen/dougu.js）の試験：node --test で動かす
import test from 'node:test';
import assert from 'node:assert/strict';
import {esc, kazu, jikoku, hi, hiName, tsuki, tsukiName, small, img, face} from '../gamen/dougu.js';

const sec = (y, m, d, h = 0, min = 0) => new Date(y, m - 1, d, h, min).getTime() / 1000;

test('esc: 危険な5文字と空・数', () => {
  assert.equal(esc('&<>"\''), '&amp;&lt;&gt;&quot;&#39;');
  assert.equal(esc(null), '');
  assert.equal(esc(undefined), '');
  assert.equal(esc(0), '0');
  assert.equal(esc(123), '123');
});

test('kazu: 3けた区切り', () => {
  assert.equal(kazu(1234567), '1,234,567');
});

test('jikoku: 時は0埋めなし、分は2けた', () => {
  assert.equal(jikoku(sec(2026, 12, 22, 3, 5)), '3:05');
  assert.equal(jikoku(sec(2026, 12, 22, 15, 30)), '15:30');
  assert.equal(jikoku(sec(2026, 12, 22, 0, 0)), '0:00');
});

test('hi: 夜鍋なら昼12時より前は前の日', () => {
  assert.deepEqual(hi(sec(2026, 12, 22, 3, 30), true), new Date(2026, 11, 21));
  assert.deepEqual(hi(sec(2026, 12, 22, 11, 59), true), new Date(2026, 11, 21));
  assert.deepEqual(hi(sec(2026, 12, 22, 12, 0), true), new Date(2026, 11, 22));
  assert.deepEqual(hi(sec(2026, 12, 22, 3, 30), false), new Date(2026, 11, 22));
  assert.deepEqual(hi(sec(2026, 12, 22, 11, 59), false), new Date(2026, 11, 22));
});

test('hiName: 日にちの言い方と夜・年またぎ', () => {
  const now = new Date(2026, 11, 22, 15, 0);
  assert.equal(hiName(new Date(2026, 11, 22), false, now), '今日');
  assert.equal(hiName(new Date(2026, 11, 21), false, now), 'きのう');
  assert.equal(hiName(new Date(2026, 11, 20), false, now), '12月20日（日）');
  assert.equal(hiName(new Date(2025, 11, 31), false, now), '2025年12月31日（水）');
  assert.equal(hiName(new Date(2026, 11, 22), true, now), '今日の夜');
  assert.equal(hiName(new Date(2026, 11, 21), true, now), 'きのうの夜');
  assert.equal(hiName(new Date(2026, 11, 20), true, now), '12月20日の夜');
  assert.equal(hiName(new Date(2025, 11, 31), false, new Date(2026, 0, 1, 9, 0)), 'きのう');
});

test('tsuki と tsukiName: 年月と今年・別年', () => {
  assert.equal(tsuki(sec(2026, 12, 22, 3, 30)), 202612);
  const y = new Date().getFullYear();
  const other = y === 2025 ? 2024 : 2025;
  assert.equal(tsukiName(y * 100 + 12), '12月');
  assert.equal(tsukiName(other * 100 + 3), `${other}年3月`);
});

test('small: 縮小絵のURL', () => {
  assert.equal(small(5, 9), '/t/5?v=9');
});

test('img: 位置・URL・lazy の有無', () => {
  const a = img(5, 9, [30, 40]);
  assert.ok(a.includes('/t/5?v=9'));
  assert.ok(a.includes('object-position:30% 40%'));
  assert.ok(a.includes('loading="lazy"'));

  const b = img(5, 9, [30, 40], false);
  assert.ok(b.includes('/t/5?v=9'));
  assert.ok(b.includes('object-position:30% 40%'));
  assert.ok(!b.includes('loading="lazy"'));
});

test('face(null): 顔なしの印', () => {
  const html = face(null);
  assert.ok(html.includes('class="face"'));
  assert.ok(html.includes('？'));
});

test('face: 横長・縦長の絵で顔が丸の中央に収まる', () => {
  const readStyle = (style, prop) => {
    const m = style.match(new RegExp(`${prop}:(-?\\d+(?:\\.\\d+)?)px`));
    assert.ok(m, `${prop} が style にある`);
    return Number(m[1]);
  };
  const check = (k, size) => {
    const html = face(k, size);
    assert.ok(html.includes('class="face"'));
    assert.ok(html.includes(small(k.image, k.v)));
    const style = html.match(/<img[^>]*style="([^"]+)"/)?.[1];
    assert.ok(style, 'img に style がある');
    const w = readStyle(style, 'width');
    const h = readStyle(style, 'height');
    const left = readStyle(style, 'left');
    const top = readStyle(style, 'top');
    const cx = left + ((k.x1 + k.x2) / 2) * w;
    const cy = top + ((k.y1 + k.y2) / 2) * h;
    assert.ok(Math.abs(cx - size / 2) <= 0.2, `横の中心ずれ: ${cx} vs ${size / 2}`);
    assert.ok(Math.abs(cy - size / 2) <= 0.2, `縦の中心ずれ: ${cy} vs ${size / 2}`);
    const longest = Math.max((k.x2 - k.x1) * w, (k.y2 - k.y1) * h);
    assert.ok(longest > 0 && longest <= size, `顔枠が丸をはみ出す: ${longest} > ${size}`);
  };

  check({image: 1, v: 2, x1: 0.2, y1: 0.1, x2: 0.4, y2: 0.5, w: 1600, h: 900}, 60);
  check({image: 3, v: 4, x1: 0.5, y1: 0.25, x2: 0.85, y2: 0.4, w: 900, h: 1600}, 80);
});
