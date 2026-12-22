// 見本の人物の絵（作り物）。試す版の絵を描くのに使う。Gemini が書いた部品
function charaSvg(o) {
  o = o && typeof o === 'object' ? o : {};
  var STYLES = ['long', 'short', 'twin', 'pony', 'bob'], WEARS = ['seifuku', 'kimono', 'coat', 'dress'], SCENES = ['umi', 'yuuyake', 'machi', 'heya', 'mori', 'yoru'];
  var normHex = function (v, fb) {
    if (typeof v !== 'string') return fb;
    var s = v.trim();
    if (/^#[0-9a-fA-F]{6}$/.test(s)) return s.toLowerCase();
    return /^#[0-9a-fA-F]{3}$/.test(s) ? ('#' + s[1] + s[1] + s[2] + s[2] + s[3] + s[3]).toLowerCase() : fb;
  };
  var mix = function (a, b, t) {
    var p2 = function (s, i) { return parseInt(s.slice(i, i + 2), 16); };
    var h = function (n) { return ('0' + Math.max(0, Math.min(255, Math.round(n))).toString(16)).slice(-2); };
    return '#' + h(p2(a, 1) + (p2(b, 1) - p2(a, 1)) * t) + h(p2(a, 3) + (p2(b, 3) - p2(a, 3)) * t) + h(p2(a, 5) + (p2(b, 5) - p2(a, 5)) * t);
  };
  var f = function (n) { return Math.round(n * 10) / 10; };

  var hair = normHex(o.hair, '#3b3347'), style = STYLES.indexOf(o.style) >= 0 ? o.style : STYLES[0];
  var eye = normHex(o.eye, '#486a8a'), cloth = normHex(o.cloth, '#3b5878');
  var wear = WEARS.indexOf(o.wear) >= 0 ? o.wear : WEARS[0], scene = SCENES.indexOf(o.scene) >= 0 ? o.scene : SCENES[0];
  var pose = (o.pose === 0 || o.pose === 1 || o.pose === 2 || o.pose === 3) ? o.pose : 0;
  var seed = typeof o.seed === 'number' && isFinite(o.seed) ? (o.seed | 0) : 0;

  var key = [hair, style, eye, cloth, wear, scene, pose, seed].join('|'), h1 = 2166136261, h2 = 5381;
  for (var i = 0; i < key.length; i++) {
    var ch = key.charCodeAt(i);
    h1 = Math.imul(h1 ^ ch, 16777619);
    h2 = Math.imul(h2, 33) ^ ch;
  }
  var p = 'c' + (h1 >>> 0).toString(36) + (h2 >>> 0).toString(36);
  var st = (seed + 0x9e3779b9) >>> 0;
  var rnd = function () {
    st = (st + 0x6d2b79f5) | 0;
    var t = Math.imul(st ^ (st >>> 15), 1 | st);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
  var grad = function (n, stops) {
    var s = '<linearGradient id="' + p + n + '" x1="0" y1="0" x2="0" y2="1">';
    for (var j = 0; j < stops.length; j++) s += '<stop offset="' + stops[j][0] + '%" stop-color="' + stops[j][1] + '"/>';
    return s + '</linearGradient>';
  };
  var cloud = function (cx, cy, s, op) {
    return '<g fill="#ffffff" opacity="' + op + '"><ellipse cx="' + f(cx) + '" cy="' + f(cy) + '" rx="' + f(26 * s) + '" ry="' + f(11 * s) + '"/>' +
      '<ellipse cx="' + f(cx - 14 * s) + '" cy="' + f(cy + 3 * s) + '" rx="' + f(16 * s) + '" ry="' + f(8 * s) + '"/>' +
      '<ellipse cx="' + f(cx + 15 * s) + '" cy="' + f(cy + 2 * s) + '" rx="' + f(17 * s) + '" ry="' + f(8.5 * s) + '"/></g>';
  };

  var tilt = f((rnd() - 0.5) * 6), sw = f((rnd() - 0.5) * 6);
  var hairD = mix(hair, '#140f1e', 0.28), hairHi = mix(hair, '#ffffff', 0.36), browC = mix(hair, '#261e2a', 0.38);
  var eyeD = mix(eye, '#101424', 0.44), eyeL = mix(eye, '#ffffff', 0.42), eyeP = mix(eye, '#0a0d18', 0.72);
  var clothD = mix(cloth, '#101522', 0.28), clothL = mix(cloth, '#ffffff', 0.26), ribbonC = mix(cloth, '#c24864', 0.48);
  var skin = '#fce4d4', skinS = '#e6bda6';
  var defs = grad('hb', [[0, hair], [100, hairD]]) + grad('eg', [[0, eyeD], [55, eye], [100, eyeL]]);

  var bg = '';
  if (scene === 'umi') {
    defs += grad('s', [[0, '#69bef2'], [100, '#e2f5ff']]) + grad('w', [[0, '#3a96d4'], [100, '#1b659e']]);
    bg = '<rect width="300" height="232" fill="url(#' + p + 's)"/>' + cloud(50 + (rnd() - 0.5) * 24, 54 + (rnd() - 0.5) * 14, 1, 0.9) +
      cloud(246 + (rnd() - 0.5) * 24, 72 + (rnd() - 0.5) * 16, 0.9, 0.85) + cloud(150 + (rnd() - 0.5) * 28, 36 + (rnd() - 0.5) * 10, 0.72, 0.78) +
      '<rect y="228" width="300" height="172" fill="url(#' + p + 'w)"/><line x1="0" y1="228" x2="300" y2="228" stroke="#d8f3ff" stroke-width="2" opacity="0.85"/>';
    for (var wi = 0; wi < 6; wi++) {
      var wy = 246 + wi * 24, wx = f(10 + rnd() * 34), ww = f(36 + rnd() * 28);
      bg += '<path d="M' + wx + ',' + wy + ' Q' + f(wx + ww * 0.5) + ',' + (wy - 3) + ' ' + f(wx + ww) + ',' + wy + '" stroke="#ffffff" stroke-width="2" fill="none" opacity="0.45" stroke-linecap="round"/>' +
        '<path d="M' + f(220 + rnd() * 32) + ',' + (wy + 8) + ' Q' + f(245 + rnd() * 24) + ',' + (wy + 5) + ' ' + f(286 - rnd() * 14) + ',' + (wy + 8) + '" stroke="#8cd6fa" stroke-width="2" fill="none" opacity="0.5" stroke-linecap="round"/>';
    }
  } else if (scene === 'yuuyake') {
    defs += grad('s', [[0, '#4e3e7a'], [48, '#d4686a'], [84, '#ffae63'], [100, '#ffd98c']]);
    var sx = f(150 + (rnd() - 0.5) * 24), sy = f(226 + (rnd() - 0.5) * 10);
    bg = '<rect width="300" height="400" fill="url(#' + p + 's)"/><circle cx="' + sx + '" cy="' + sy + '" r="112" fill="#ffd67a" opacity="0.28"/><circle cx="' + sx + '" cy="' + sy + '" r="86" fill="#ffea99"/>' +
      '<ellipse cx="' + f(58 + rnd() * 26) + '" cy="' + f(64 + rnd() * 16) + '" rx="42" ry="9" fill="#ffba82" opacity="0.42"/><ellipse cx="' + f(236 - rnd() * 24) + '" cy="' + f(90 + rnd() * 16) + '" rx="46" ry="10" fill="#ffba82" opacity="0.38"/>' +
      '<rect y="278" width="300" height="122" fill="#5e3654"/><rect x="' + f(sx - 44) + '" y="292" width="88" height="4" rx="2" fill="#ffc478" opacity="0.55"/>' +
      '<rect x="' + f(sx - 30) + '" y="310" width="60" height="3.5" rx="2" fill="#ffc478" opacity="0.45"/><rect x="' + f(sx - 56) + '" y="334" width="112" height="3" rx="2" fill="#ffc478" opacity="0.35"/>';
  } else if (scene === 'machi') {
    defs += grad('s', [[0, '#96bbe0'], [100, '#e6eff8']]);
    bg = '<rect width="300" height="400" fill="url(#' + p + 's)"/>' + cloud(86 + (rnd() - 0.5) * 28, 48 + (rnd() - 0.5) * 10, 0.85, 0.72);
    var farB = [[0, 44, 152], [40, 48, 126], [84, 42, 174], [122, 54, 194], [174, 46, 166], [216, 44, 122], [256, 46, 154]];
    for (var bi = 0; bi < farB.length; bi++) {
      var by0 = f(farB[bi][2] + (rnd() - 0.5) * 18);
      bg += '<rect x="' + farB[bi][0] + '" y="' + by0 + '" width="' + farB[bi][1] + '" height="' + f(400 - by0) + '" fill="#839cb8"/>';
    }
    var nearB = [[0, 46, 134], [44, 44, 174], [86, 36, 218], [184, 38, 208], [218, 42, 156], [258, 44, 118]], winD = '';
    for (var ni = 0; ni < nearB.length; ni++) {
      var nx = nearB[ni][0], nw = nearB[ni][1], ny = f(nearB[ni][2] + (rnd() - 0.5) * 16), ww2 = nw - 16;
      bg += '<rect x="' + nx + '" y="' + ny + '" width="' + nw + '" height="' + f(400 - ny) + '" fill="#4d6380"/>';
      for (var wy2 = ny + 12; wy2 < 292; wy2 += 18) winD += 'M' + (nx + 8) + ',' + f(wy2) + 'h' + ww2 + 'v6h-' + ww2 + 'z';
    }
    bg += '<path d="' + winD + '" fill="#dce9f6" opacity="0.5"/>';
  } else if (scene === 'heya') {
    defs += grad('s', [[0, '#f5ede2'], [100, '#e6d8c4']]) + grad('w', [[0, '#b8dff7'], [100, '#ebf7ff']]);
    bg = '<rect width="300" height="400" fill="url(#' + p + 's)"/><rect y="286" width="300" height="114" fill="#dfd0ba"/><rect y="283" width="300" height="5" fill="#cbb79c"/>' +
      '<rect x="38" y="28" width="224" height="218" fill="url(#' + p + 'w)"/>' + cloud(96 + (rnd() - 0.5) * 22, 74 + (rnd() - 0.5) * 12, 0.72, 0.85) +
      cloud(210 + (rnd() - 0.5) * 20, 108 + (rnd() - 0.5) * 14, 0.65, 0.78) + '<line x1="150" y1="28" x2="150" y2="246" stroke="#ffffff" stroke-width="5"/>' +
      '<line x1="38" y1="136" x2="262" y2="136" stroke="#ffffff" stroke-width="5"/><rect x="38" y="28" width="224" height="218" fill="none" stroke="#ffffff" stroke-width="8"/>' +
      '<rect x="28" y="244" width="244" height="10" rx="2" fill="#ffffff"/><path d="M16,24 L68,24 Q58,136 46,196 Q58,248 64,296 L16,296 Z M284,24 L232,24 Q242,136 254,196 Q242,248 236,296 L284,296 Z" fill="#d7bea4"/>' +
      '<path d="M36,24 Q32,148 34,296 M264,24 Q268,148 266,296" stroke="#bda084" stroke-width="3" fill="none" opacity="0.65"/><rect x="12" y="20" width="276" height="6" rx="3" fill="#9c8066"/>';
  } else if (scene === 'mori') {
    defs += grad('s', [[0, '#d2ebd0'], [65, '#8ec293'], [100, '#5a9064']]);
    bg = '<rect width="300" height="400" fill="url(#' + p + 's)"/><polygon points="48,0 112,0 198,400 128,400" fill="#f5fce2" opacity="0.2"/>' +
      '<circle cx="44" cy="240" r="64" fill="#5e9468"/><circle cx="256" cy="232" r="68" fill="#5e9468"/>' +
      '<rect x="' + f(16 + (rnd() - 0.5) * 10) + '" y="76" width="20" height="324" fill="#6b5444"/><rect x="' + f(62 + (rnd() - 0.5) * 12) + '" y="94" width="14" height="306" fill="#7c6352"/>' +
      '<rect x="' + f(234 + (rnd() - 0.5) * 12) + '" y="90" width="15" height="310" fill="#7c6352"/><rect x="' + f(278 + (rnd() - 0.5) * 10) + '" y="74" width="22" height="326" fill="#6b5444"/>' +
      '<g fill="#3c7048"><circle cx="26" cy="54" r="56"/><circle cx="94" cy="24" r="46"/><circle cx="206" cy="22" r="48"/><circle cx="276" cy="56" r="58"/></g>' +
      '<g fill="#518b5d"><circle cx="14" cy="112" r="42"/><circle cx="68" cy="72" r="38"/><circle cx="234" cy="74" r="40"/><circle cx="288" cy="116" r="42"/></g>' +
      '<circle cx="' + f(72 + rnd() * 24) + '" cy="' + f(146 + rnd() * 24) + '" r="9" fill="#eef9d4" opacity="0.34"/><circle cx="' + f(224 - rnd() * 22) + '" cy="' + f(168 + rnd() * 26) + '" r="11" fill="#eef9d4" opacity="0.3"/>';
  } else {
    defs += grad('s', [[0, '#0d1733'], [58, '#1d305c'], [100, '#304b80']]);
    var mx = f(56 + (rnd() - 0.5) * 14), my = f(64 + (rnd() - 0.5) * 12);
    bg = '<rect width="300" height="400" fill="url(#' + p + 's)"/><circle cx="' + f(mx - 2) + '" cy="' + my + '" r="28" fill="#fff4c4" opacity="0.14"/>' +
      '<path d="M' + f(mx + 10) + ',' + f(my - 16) + ' A20,20 0 1,0 ' + f(mx + 10) + ',' + f(my + 16) + ' A17,17 0 1,1 ' + f(mx + 10) + ',' + f(my - 16) + ' Z" fill="#fff4c4"/>';
    for (var si = 0; si < 13; si++) {
      var stx = f(16 + rnd() * 268), sty = f(14 + rnd() * 176), ss = f(1.2 + rnd() * 1.4), r4 = f(4.5 + rnd() * 2.5);
      bg += si < 3
        ? '<path d="M' + stx + ',' + f(sty - r4) + ' Q' + stx + ',' + sty + ' ' + f(stx + r4) + ',' + sty + ' Q' + stx + ',' + sty + ' ' + stx + ',' + f(sty + r4) + ' Q' + stx + ',' + sty + ' ' + f(stx - r4) + ',' + sty + ' Q' + stx + ',' + sty + ' ' + stx + ',' + f(sty - r4) + ' Z" fill="#fffbe6" opacity="0.9"/>'
        : '<circle cx="' + stx + '" cy="' + sty + '" r="' + ss + '" fill="#fffbe6" opacity="' + f(0.55 + rnd() * 0.4) + '"/>';
    }
    bg += '<path d="M0,316 Q80,286 164,308 T300,298 L300,400 L0,400 Z" fill="#122040"/>';
  }

  var capB = '<path d="M84,154 C82,94 110,74 150,74 C190,74 218,94 216,154 C216,192 204,212 186,220 L114,220 C96,212 84,192 84,154 Z" fill="url(#' + p + 'hb)"/>';
  var hairB = style === 'long'
    ? '<path d="M78,155 C76,92 108,72 150,72 C192,72 224,92 222,155 C224,234 ' + f(236 + sw) + ',304 ' + f(232 + sw) + ',376 Q' + f(194 + sw) + ',362 150,378 Q' + f(106 + sw) + ',362 ' + f(68 + sw) + ',376 C' + f(64 + sw) + ',304 76,234 78,155 Z" fill="url(#' + p + 'hb)"/>'
    : style === 'twin'
      ? '<path d="M86,124 C56,128 36,176 34,248 C34,290 ' + f(44 + sw) + ',322 ' + f(58 + sw) + ',342 C68,312 72,276 76,232 C78,194 82,160 92,144 Z M214,124 C244,128 264,176 266,248 C266,290 ' + f(256 + sw) + ',322 ' + f(242 + sw) + ',342 C232,312 228,276 224,232 C222,194 218,160 208,144 Z" fill="url(#' + p + 'hb)"/>' +
        '<path d="M56,172 Q46,214 48,256 M244,172 Q254,214 252,256" stroke="' + hairHi + '" stroke-width="4" fill="none" stroke-linecap="round" opacity="0.45"/>' + capB + '<circle cx="84" cy="130" r="7.5" fill="' + ribbonC + '"/><circle cx="216" cy="130" r="7.5" fill="' + ribbonC + '"/>'
      : style === 'pony'
        ? '<path d="M172,86 C192,50 236,56 248,118 C258,172 ' + f(252 + sw) + ',228 ' + f(236 + sw) + ',270 C222,244 218,204 212,162 C206,128 194,104 176,98 Z" fill="url(#' + p + 'hb)"/>' +
          '<path d="M204,76 Q234,94 240,148" stroke="' + hairHi + '" stroke-width="4.5" fill="none" stroke-linecap="round" opacity="0.5"/>' + capB + '<ellipse cx="180" cy="81" rx="9" ry="5.5" transform="rotate(-24 180 81)" fill="' + ribbonC + '"/>'
        : style === 'bob'
          ? '<path d="M76,158 C76,94 108,74 150,74 C192,74 224,94 224,158 C226,204 216,232 194,240 L106,240 C84,232 74,204 76,158 Z" fill="url(#' + p + 'hb)"/>'
          : capB;

  var neck = '<path d="M132,202 L168,202 L171,268 Q150,282 129,268 Z" fill="' + skin + '"/><path d="M132,212 Q150,242 168,212 L168,233 Q150,250 132,233 Z" fill="' + skinS + '"/>';
  var body = wear === 'seifuku'
    ? neck + '<path d="M128,258 C96,262 68,278 60,308 L52,445 L248,445 L240,308 C232,278 204,262 172,258 Z" fill="' + cloth + '"/><path d="M129,254 L171,254 L150,308 Z" fill="#f8f6f2"/>' +
      '<path d="M127,256 C100,262 78,274 72,296 L98,324 L150,308 L202,324 L228,296 C222,274 200,262 173,256 L150,304 Z" fill="' + clothD + '"/>' +
      '<path d="M80,295 L100,317 L150,302 L200,317 L220,295" stroke="#f8f6f2" stroke-width="2.2" fill="none" stroke-linejoin="round"/>' +
      '<path d="M150,306 L132,320 L137,334 L150,315 L163,334 L168,320 Z" fill="' + ribbonC + '"/><circle cx="150" cy="308" r="5" fill="' + mix(ribbonC, '#180d14', 0.2) + '"/>'
    : wear === 'kimono'
      ? '<path d="M122,248 Q150,242 178,248 L180,268 L120,268 Z" fill="' + clothD + '"/>' + neck +
        '<path d="M126,258 C94,266 68,284 62,318 L54,445 L246,445 L238,318 C232,284 206,266 174,258 Z" fill="' + cloth + '"/>' +
        '<path d="M129,250 L138,250 L156,286 L147,286 Z" fill="#f9f7f3"/><path d="M117,252 L129,252 L156,306 L144,306 Z" fill="' + clothD + '"/>' +
        '<path d="M171,250 L162,250 L144,286 L153,286 Z" fill="#f9f7f3"/><path d="M183,252 L171,252 L138,318 L150,318 Z" fill="' + clothD + '"/>' +
        '<line x1="138" y1="318" x2="132" y2="372" stroke="' + clothD + '" stroke-width="2"/><rect x="54" y="372" width="192" height="73" fill="' + mix(cloth, '#d4b06a', 0.48) + '"/><line x1="54" y1="396" x2="246" y2="396" stroke="#f8f4ea" stroke-width="4.5"/>'
      : wear === 'coat'
        ? '<path d="M120,248 Q150,240 180,248 L184,270 L116,270 Z" fill="' + clothD + '"/>' + neck +
          '<path d="M128,248 L172,248 L176,268 L176,348 L124,348 L124,268 Z" fill="' + mix(cloth, '#f7f4ef', 0.78) + '"/><line x1="129" y1="257" x2="171" y2="257" stroke="' + mix(cloth, '#b5ada3', 0.65) + '" stroke-width="1.5"/>' +
          '<path d="M124,258 C94,262 66,276 58,308 L52,445 L248,445 L242,308 C234,276 206,262 176,258 L150,334 Z" fill="' + cloth + '"/>' +
          '<path d="M124,258 L104,296 L116,304 L106,314 L148,334 Z M176,258 L196,296 L184,304 L194,314 L152,334 Z" fill="' + clothD + '"/>' +
          '<line x1="150" y1="334" x2="150" y2="445" stroke="' + clothD + '" stroke-width="2"/><g fill="' + clothD + '"><circle cx="132" cy="348" r="4.2"/><circle cx="168" cy="348" r="4.2"/><circle cx="132" cy="382" r="4.2"/><circle cx="168" cy="382" r="4.2"/></g>'
        : neck + '<path d="M126,260 C92,262 66,280 62,312 L54,445 L246,445 L238,312 C234,280 208,262 174,260 Q150,278 126,260 Z" fill="' + cloth + '"/>' +
          '<path d="M128,256 Q108,272 118,286 Q134,290 149,276 Z M172,256 Q192,272 182,286 Q166,290 151,276 Z" fill="#f8f6f2"/>' +
          '<circle cx="150" cy="278" r="4.5" fill="' + clothD + '"/><path d="M84,348 Q150,360 216,348" stroke="' + clothL + '" stroke-width="2.2" fill="none" opacity="0.5"/><path d="M118,326 L112,445 M182,326 L188,445" stroke="' + clothD + '" stroke-width="1.8" opacity="0.28"/>';

  var fy = pose === 3 ? -7 : 0, ey = 162 + fy, by = 142 + fy + (pose >= 2 ? -2 : 0), my = 199 + fy, eyes = '';
  if (pose === 3) {
    eyes = '<path d="M109,' + ey + ' Q123,' + (ey + 8) + ' 137,' + (ey - 1) + ' M163,' + (ey - 1) + ' Q177,' + (ey + 8) + ' 191,' + ey + '" stroke="#2a212c" stroke-width="3" fill="none" stroke-linecap="round"/>' +
      '<path d="M113,' + (ey - 7) + ' Q123,' + (ey - 10) + ' 134,' + (ey - 6) + ' M166,' + (ey - 6) + ' Q177,' + (ey - 10) + ' 187,' + (ey - 7) + '" stroke="#c79b86" stroke-width="1.2" fill="none" opacity="0.65"/>';
  } else {
    var eb = ey + (pose === 2 ? 7 : 10), gx = pose === 1 ? -1.5 : 0;
    var sl = 'M109,' + (ey + 1) + ' Q123,' + (ey - 11) + ' 137,' + (ey + 1) + ' Q123,' + eb + ' 109,' + (ey + 1) + ' Z';
    var sr = 'M163,' + (ey + 1) + ' Q177,' + (ey - 11) + ' 191,' + (ey + 1) + ' Q177,' + eb + ' 163,' + (ey + 1) + ' Z';
    defs += '<clipPath id="' + p + 'ec"><path d="' + sl + '"/><path d="' + sr + '"/></clipPath>';
    eyes = '<path d="' + sl + '" fill="#ffffff"/><path d="' + sr + '" fill="#ffffff"/><g clip-path="url(#' + p + 'ec)"><rect x="106" y="' + (ey - 12) + '" width="88" height="6" fill="#dce3ef" opacity="0.55"/>';
    for (var ei = 0; ei < 2; ei++) {
      var ex = f((ei === 0 ? 123 : 177) + gx);
      eyes += '<ellipse cx="' + ex + '" cy="' + (ey + 1) + '" rx="8.8" ry="9.6" fill="url(#' + p + 'eg)"/><ellipse cx="' + ex + '" cy="' + (ey + 1) + '" rx="4.2" ry="4.8" fill="' + eyeP + '"/>' +
        '<circle cx="' + f(ex - 3.2) + '" cy="' + f(ey - 3.2) + '" r="2.6" fill="#ffffff"/><circle cx="' + f(ex + 2.8) + '" cy="' + f(ey + 3.6) + '" r="1.2" fill="#ffffff" opacity="0.88"/>';
    }
    eyes += '</g><path d="M107,' + (ey + 1) + ' Q123,' + (ey - 12) + ' 138,' + (ey + 1) + ' M162,' + (ey + 1) + ' Q177,' + (ey - 12) + ' 193,' + (ey + 1) + '" stroke="#2a212c" stroke-width="3.2" fill="none" stroke-linecap="round"/>' +
      '<path d="M112,' + (ey - 12) + ' Q123,' + (ey - 15) + ' 134,' + (ey - 11) + ' M166,' + (ey - 11) + ' Q177,' + (ey - 15) + ' 188,' + (ey - 12) + '" stroke="#c79b86" stroke-width="1.1" fill="none" opacity="0.55"/>';
  }
  var mouth = pose === 2
    ? '<path d="M139,' + (my - 2) + ' Q150,' + (my + 10) + ' 161,' + (my - 2) + ' Q150,' + (my + 1) + ' 139,' + (my - 2) + ' Z" fill="#e2888e" stroke="#b6686c" stroke-width="1.3"/>'
    : '<path d="M143,' + my + ' Q150,' + (my + (pose === 1 ? 5 : 4)) + ' 157,' + (my - (pose === 1 ? 1 : 0)) + '" stroke="#b6686c" stroke-width="2" fill="none" stroke-linecap="round"/>';
  var face = '<ellipse cx="94" cy="171" rx="8.5" ry="14.5" fill="' + skin + '"/><ellipse cx="206" cy="171" rx="8.5" ry="14.5" fill="' + skin + '"/>' +
    '<path d="M92,164 Q89,171 93,178 M208,164 Q211,171 207,178" stroke="' + skinS + '" stroke-width="1.4" fill="none"/>' +
    '<path d="M95,155 C95,105 118,88 150,88 C182,88 205,105 205,155 C205,188 188,215 150,227 C112,215 95,188 95,155 Z" fill="' + skin + '"/>' +
    '<g fill="#f09ea4" opacity="' + (pose === 2 ? '0.4' : '0.28') + '"><ellipse cx="114" cy="' + (180 + fy) + '" rx="11" ry="5.2"/><ellipse cx="186" cy="' + (180 + fy) + '" rx="11" ry="5.2"/></g>' +
    eyes + '<path d="M111,' + (by + 2) + ' Q123,' + (by - 3) + ' 136,' + (by + 1) + ' M164,' + (by + 1) + ' Q177,' + (by - 3) + ' 189,' + (by + 2) + '" stroke="' + browC + '" stroke-width="2.1" fill="none" stroke-linecap="round"/>' +
    '<path d="M149.5,' + (176 + fy) + ' Q148.5,' + (181 + fy) + ' 151,' + (183 + fy) + '" stroke="' + skinS + '" stroke-width="1.6" fill="none" stroke-linecap="round"/>' + mouth;

  var bf = pose === 3 ? -3 : 0, b1 = 132 + bf, b2 = 136 + bf;
  var hairF = (style === 'long'
    ? '<path d="M84,158 C82,96 110,74 150,74 C190,74 218,96 216,158 C216,204 212,248 ' + f(206 + sw) + ',284 C202,248 202,198 202,148 C196,136 184,126 174,' + b2 + ' C166,120 156,114 146,' + b2 + ' C134,118 122,126 112,' + b2 + ' C106,128 100,138 98,148 C98,198 98,248 ' + f(94 + sw) + ',284 C88,248 84,204 84,158 Z" fill="' + hair + '"/>'
    : style === 'short'
      ? '<path d="M86,152 C84,96 110,74 150,74 C190,74 216,96 214,152 L208,176 C203,164 202,146 200,136 L184,' + b1 + ' L172,' + (b1 - 10) + ' L158,' + b2 + ' L144,' + (b1 - 8) + ' L128,' + b2 + ' L116,' + (b1 - 6) + ' L100,136 C98,146 97,164 92,176 Z" fill="' + hair + '"/>'
      : style === 'twin'
        ? '<path d="M86,154 C84,96 110,74 150,74 C190,74 216,96 214,154 C212,180 206,198 198,210 C200,186 202,164 201,142 L182,' + b1 + ' L164,' + (b1 - 8) + ' L150,' + b2 + ' L136,' + (b1 - 8) + ' L118,' + b1 + ' L99,142 C98,164 100,186 102,210 C94,198 88,180 86,154 Z" fill="' + hair + '"/>'
        : style === 'pony'
          ? '<path d="M88,150 C86,96 112,74 150,74 C188,74 214,96 212,150 C208,174 204,188 198,196 C201,176 202,154 200,136 C190,124 176,118 164,' + b1 + ' C156,114 146,114 136,' + b1 + ' C124,118 110,124 100,136 C98,154 99,176 102,196 C96,188 92,174 88,150 Z" fill="' + hair + '"/>'
          : '<path d="M78,158 C78,94 108,74 150,74 C192,74 222,94 222,158 C222,200 212,226 192,236 C200,214 204,182 203,134 L172,' + b1 + ' L168,' + (b1 - 12) + ' L164,' + b1 + ' L136,' + b1 + ' L132,' + (b1 - 12) + ' L128,' + b1 + ' L97,134 C96,182 100,214 108,236 C88,226 78,200 78,158 Z" fill="' + hair + '"/>') +
    '<path d="M108,118 Q126,105 144,111 Q126,112 110,122 Z M156,111 Q174,105 192,118 Q174,112 158,116 Z" fill="' + hairHi + '" opacity="0.72"/>';

  var pT = [[0, 0, 1, tilt], [10, 6, 1.09, 5 + tilt], [-16, 14, 0.9, -3 + tilt], [0, -4, 1.02, -4 + tilt]][pose];
  var tr = 'translate(' + f(150 + pT[0]) + ',' + f(200 + pT[1]) + ') rotate(' + f(pT[3]) + ') scale(' + pT[2] + ') translate(-150,-200)';
  return '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 300 400" preserveAspectRatio="xMidYMid slice" width="100%" height="100%">' +
    '<defs>' + defs + '</defs>' + bg + '<g transform="' + tr + '">' + hairB + body + face + hairF + '</g></svg>';
}
