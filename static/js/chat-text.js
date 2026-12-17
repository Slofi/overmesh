// Shared chat-text renderer (S546 OM-LOC).
//
// One helper for every chat/feed text site in both the main app and OM Lite.
// It escapes every piece of message text BEFORE inserting it, and recognises
// only the position-share forms:
//   - https://osm.org/?mlat=..&mlon=..[&zoom=N]
//   - https://www.openstreetmap.org/?mlat=..&mlon=..[&zoom=N][#map=..]
//   - geo:<lat>,<lon>[;u=..]  (RFC 5870, ;u ignored)
//   - a message STARTING with "📍 <lat>, <lon>" (the older share form)
// Nothing else is linkified. Coordinates are parsed as numbers and accepted
// only in range and not (0,0); HTML attributes are built from those parsed
// numbers, never from raw message text.
(function (root) {
  'use strict';

  function escHtml(s) {
    if (s == null) return '';
    return String(s).replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;').replace(/"/g, '&quot;');
  }

  function parseCoordPair(latRaw, lonRaw) {
    const latS = String(latRaw == null ? '' : latRaw).trim();
    const lonS = String(lonRaw == null ? '' : lonRaw).trim();
    if (!/^-?\d+(?:\.\d+)?$/.test(latS) || !/^-?\d+(?:\.\d+)?$/.test(lonS)) return null;
    const lat = Number(latS);
    const lon = Number(lonS);
    if (!Number.isFinite(lat) || !Number.isFinite(lon)) return null;
    if (lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
    if (lat === 0 && lon === 0) return null;
    return { lat, lon };
  }

  function coordStr(n) {
    return String(Number(n));
  }

  function isTokenStart(raw, idx) {
    if (idx <= 0) return true;
    // Do not match inside another word/URL; punctuation, whitespace and emoji
    // before the token are fine.
    return !/[A-Za-z0-9_/.:-]/.test(raw[idx - 1]);
  }

  function isTokenEnd(raw, idx) {
    if (idx >= raw.length) return true;
    const ch = raw[idx];
    // A clean token ends at whitespace or a closing bracket. Punctuation counts
    // only when it is the end of a sentence (followed by whitespace/end), so a
    // malformed value such as zoom=17.5, geo:46,14,55 or a ';u=abc' suffix
    // stays plain text instead of being linked partially.
    if (/\s/.test(ch) || ch === ')' || ch === ']' || ch === '}') return true;
    if (ch === '.' || ch === ',' || ch === ';' || ch === '!' || ch === '?') {
      return idx + 1 >= raw.length || /\s/.test(raw[idx + 1]);
    }
    return false;
  }

  // S546 OM-LOC2: the age a share carried as a trailing "(fix N ... old)" is
  // kept as plain text only; it never goes into markup except escaped data-*.
  function parseFixAge(raw) {
    const m = /\((fix\s+\d+[^()\r\n]*?old)\)\s*$/i.exec(String(raw == null ? '' : raw));
    return m ? m[1] : '';
  }

  function omControlHtml(lat, lon, share) {
    const latS = coordStr(lat);
    const lonS = coordStr(lon);
    const safeLabel = share.label == null ? '' : String(share.label);
    const safeSender = share.sender == null ? '' : String(share.sender);
    const safeTs = share.ts === '' || share.ts == null || !Number.isFinite(Number(share.ts))
      ? ''
      : String(Number(share.ts));
    const safeFix = share.fixAge == null ? '' : String(share.fixAge);
    return `<button type="button" class="chat-pos-btn" data-om-label="${escHtml(safeLabel)}" data-om-sender="${escHtml(safeSender)}" data-om-ts="${escHtml(safeTs)}" data-om-fix="${escHtml(safeFix)}" onclick="event.preventDefault();event.stopPropagation();showSharedPosition(${latS},${lonS},this.dataset.omLabel,this.dataset.omSender,this.dataset.omTs,this.dataset.omFix)" title="Show this shared position on the OverMesh map">Show on OM map</button>`;
  }

  function osmControlHtml(href) {
    return `<a class="chat-pos-link" href="${escHtml(href)}" target="_blank" rel="noopener noreferrer">OSM</a>`;
  }

  // Recognise one OSM URL token. The regex captures only numeric parts; a
  // recognised token is rebuilt from the parsed numbers.
  const OSM_RE = /https:\/\/(osm\.org|www\.openstreetmap\.org)\/\?mlat=(-?\d+(?:\.\d+)?)&mlon=(-?\d+(?:\.\d+)?)(?:&zoom=(\d{1,3}))?(?:#map=(\d{1,3})\/(-?\d+(?:\.\d+)?)\/(-?\d+(?:\.\d+)?))?/g;
  const GEO_RE = /geo:(-?\d+(?:\.\d+)?),(-?\d+(?:\.\d+)?)(?:;u=\d+(?:\.\d+)?)?/g;

  function _validZoom(raw) {
    if (raw == null) return null;
    const z = Number(raw);
    return Number.isInteger(z) && z >= 0 && z <= 22 ? z : NaN;
  }

  function _collectOsmMatches(raw, share, out) {
    OSM_RE.lastIndex = 0;
    let m;
    while ((m = OSM_RE.exec(raw))) {
      const end = m.index + m[0].length;
      if (!isTokenStart(raw, m.index) || !isTokenEnd(raw, end)) continue;
      const coords = parseCoordPair(m[2], m[3]);
      if (!coords) continue;
      const zoom = _validZoom(m[4]);
      if (Number.isNaN(zoom)) continue;
      let frag = '';
      if (m[5] != null) {
        const fz = _validZoom(m[5]);
        const fc = parseCoordPair(m[6], m[7]);
        if (Number.isNaN(fz) || !fc) continue;
        frag = `#map=${fz}/${coordStr(fc.lat)}/${coordStr(fc.lon)}`;
      }
      let href = `https://${m[1]}/?mlat=${coordStr(coords.lat)}&mlon=${coordStr(coords.lon)}`;
      if (zoom != null) href += `&zoom=${zoom}`;
      href += frag;
      out.push({ index: m.index, end, html: osmControlHtml(href) });
    }
  }

  function _collectGeoMatches(raw, share, out) {
    GEO_RE.lastIndex = 0;
    let m;
    while ((m = GEO_RE.exec(raw))) {
      const end = m.index + m[0].length;
      if (!isTokenStart(raw, m.index) || !isTokenEnd(raw, end)) continue;
      const coords = parseCoordPair(m[1], m[2]);
      if (!coords) continue;
      out.push({ index: m.index, end, html: omControlHtml(coords.lat, coords.lon, share) });
    }
  }

  function renderChatText(text, ctx) {
    const raw = text == null ? '' : String(text);
    const label = ctx && ctx.label != null ? String(ctx.label) : '';
    // S546 OM-LOC2: sender, message time (unix seconds) and the fix age travel
    // as separate escaped data-* values, never as JS/HTML built from message text.
    const sender = ctx && ctx.sender != null ? String(ctx.sender) : '';
    const tsNum = ctx && ctx.ts != null && ctx.ts !== '' ? Number(ctx.ts) : NaN;
    const ts = Number.isFinite(tsNum) && tsNum > 0 ? tsNum : '';
    const share = { label, sender, ts, fixAge: parseFixAge(raw) };

    // Legacy format: a message that STARTS with "📍 <lat>, <lon>". Keep the
    // text (escaped) and add the OM control right after the coordinates; any
    // "(fix 6 min old)" suffix stays plain text after the control.
    const legacy = /^📍\s+(-?\d+(?:\.\d+)?),\s*(-?\d+(?:\.\d+)?)(?=$|\s|[).;!?])/.exec(raw);
    if (legacy) {
      const coords = parseCoordPair(legacy[1], legacy[2]);
      if (!coords) return escHtml(raw);
      const cut = legacy[0].length;
      return escHtml(raw.slice(0, cut))
        + ' '
        + omControlHtml(coords.lat, coords.lon, share)
        + escHtml(raw.slice(cut));
    }

    const matches = [];
    _collectOsmMatches(raw, share, matches);
    _collectGeoMatches(raw, share, matches);
    if (!matches.length) return escHtml(raw);

    matches.sort((a, b) => a.index - b.index);
    let out = '';
    let last = 0;
    for (const m of matches) {
      if (m.index < last) continue;
      out += escHtml(raw.slice(last, m.index)) + m.html;
      last = m.end;
    }
    out += escHtml(raw.slice(last));
    return out;
  }

  root.OMChatText = {
    renderChatText,
    parseCoordPair,
    escapeHtml: escHtml,
  };
})(typeof window !== 'undefined' ? window : globalThis);
