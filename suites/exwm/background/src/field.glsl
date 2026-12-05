// Field pass, at 1/scale resolution. Writes the raw domain-warped fbm value
// (Inigo Quilez's f(p + 4 fbm(p + 4 fbm(p)))) into a float texture, not a
// colour. Time is the third noise axis, so it morphs forever, never repeats.

float hash(vec3 p) {
  p = fract(p * vec3(0.1031, 0.1030, 0.0973));
  p += dot(p, p.yxz + 33.33);
  return fract((p.x + p.y) * p.z);
}

// 3D value noise
float noise(vec3 x) {
  vec3 i = floor(x), f = fract(x);
  f = f * f * (3.0 - 2.0 * f);
  return mix(mix(mix(hash(i),               hash(i + vec3(1,0,0)), f.x),
                 mix(hash(i + vec3(0,1,0)), hash(i + vec3(1,1,0)), f.x), f.y),
             mix(mix(hash(i + vec3(0,0,1)), hash(i + vec3(1,0,1)), f.x),
                 mix(hash(i + vec3(0,1,1)), hash(i + vec3(1,1,1)), f.x), f.y), f.z);
}

const mat2 rot = mat2(0.8, 0.6, -0.6, 0.8);

float fbm(vec2 p, float z) {
  float f = 0.0, a = 0.5;
  for (int i = 0; i < int(octaves); i++) {
    f += a * noise(vec3(p, z));
    p = rot * p * 2.02;
    a *= 0.5;
  }
  return f / (1.0 - pow(0.5, octaves));
}

void main() {
  vec2 p = gl_FragCoord.xy / res.y * freq;
  vec2 q = vec2(fbm(p, t), fbm(p + vec2(5.2, 1.3), t));
  vec2 r = vec2(fbm(p + 4.0 * q + vec2(1.7, 9.2), t * 1.3),
                fbm(p + 4.0 * q + vec2(8.3, 2.8), t * 1.3));
  float f = fbm(p + 4.0 * r, t * 0.7);
  o = vec4(f, length(q), r.x, 1.0);
}
