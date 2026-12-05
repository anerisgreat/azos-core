// Display pass, at full resolution: one bilinear read of the field texture,
// then terraces and contour lines. Contours use screen-space derivatives, so
// lines keep a constant pixel width however steep the field is.

// 1 on a line of width linew px centred on x's integer crossings
float isoLine(float x) {
  float d = abs(fract(x + 0.5) - 0.5) / max(fwidth(x), 1e-6);
  return 1.0 - smoothstep(0.5 * linew - 0.5, 0.5 * linew + 0.5, d);
}

void main() {
  float fu = (texture(field, gl_FragCoord.xy / res).r - 0.5) * contrast + 0.5;
  float f = clamp(fu, 0.0, 1.0);
  float x = fu * bands;
  float terrace = clamp(floor(x) / (bands - 1.0), 0.0, 1.0);
  // Where the stretch clamps the field flat, every pixel would pass the
  // contour test and the region would flood; only draw interior crossings.
  float inner = step(0.5, x) * step(x, bands - 0.5);

  float v;
  if (mode < 0.5)      v = f;                                       // 0: soft
  else if (mode < 1.5) v = terrace;                                 // 1: terraces
  else if (mode < 2.5) v = isoLine(x) * inner;                      // 2: lines only
  else if (mode < 3.5) v = max(0.4 * terrace, isoLine(x) * inner);  // 3: terraces + lines
  else                 v = max(0.35 * step(0.5, f), isoLine(f - 0.5)); // 4: two-tone ink
  o = tint(v);
}
