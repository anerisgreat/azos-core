/* azos-bg: animated background for see-through Emacs frames under EXWM.
 *
 * Draws a slowly morphing domain-warped fbm pattern (field.glsl +
 * display.glsl) into a full-screen override-redirect window kept at the
 * bottom of the stack, so EXWM ignores it and every other window sits on top.
 * Rendering is two-pass: the expensive noise field goes into a float texture
 * at 1/scale resolution, and a cheap full-resolution pass draws terraces and
 * constant-width contour lines from it.
 *
 * Emacs frames are made see-through by picom (a colour-to-alpha shader on
 * frames carrying an _AZOS_BG property), not by this program. It only renders
 * while a compositing manager owns _NET_WM_CM_S0, and prints "composited"
 * after the first frame it shows (and "uncomposited" when the compositor
 * goes), so Emacs knows when it's safe to let the background show through.
 * SIGSTOP/SIGCONT pause it, keeping the last frame on screen; time does not
 * jump on resume.
 *
 * Settings can change while it runs: "NAME VALUE" lines on stdin (Emacs
 * sends "fps N" as the power profile or charger state changes).
 *
 * --snapshot FILE renders one frame offscreen to a PPM and exits (no
 * compositor needed), for checking settings without touching the screen.
 */
#define _POSIX_C_SOURCE 200809L
#include <EGL/egl.h>
#include <GLES3/gl3.h>
#include <X11/Xatom.h>
#include <X11/Xlib.h>
#include <X11/Xutil.h>
#include <X11/extensions/Xfixes.h>
#include <X11/extensions/shape.h>
#include <errno.h>
#include <math.h>
#include <poll.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

#ifndef AZOS_BG_SHADER_DIR
#define AZOS_BG_SHADER_DIR "."
#endif

/* Float settings. Every one is also a shader uniform of the same name. */
static struct param {
    const char *name;
    float value;
    const char *help;
} params[] = {
    {"intensity", 0.07f, "largest step away from the base colour (0..1)"},
    {"fps", 30.0f, "frames per second (0: freeze on the current frame)"},
    {"scale", 5.0f, "noise field resolution divisor"},
    {"speed", 0.005f, "animation time units per second"},
    {"mode", 3.0f, "0 soft, 1 terraces, 2 lines, 3 terraces+lines, 4 ink"},
    {"octaves", 6.0f, "fbm octaves"},
    {"freq", 1.6f, "base noise frequency per screen height"},
    {"bands", 6.0f, "terrace steps / contour levels"},
    {"contrast", 1.8f, "field stretch around 0.5 before banding"},
    {"linew", 1.2f, "contour line width in pixels"},
};
#define NPARAMS (sizeof params / sizeof params[0])

static float param(const char *name) {
    for (size_t i = 0; i < NPARAMS; i++)
        if (!strcmp(params[i].name, name)) return params[i].value;
    abort();
}

static float base[3] = {1.0f, 1.0f, 0xe0 / 255.0f}; /* LightYellow */
static const char *shader_dir = AZOS_BG_SHADER_DIR;
static const char *snapshot;
static int snap_w = 1280, snap_h = 720;
static double t0;

static void usage(FILE *f) {
    fprintf(f, "usage: azos-bg [--color RRGGBB] [--NAME VALUE]...\n\n");
    fprintf(f, "  --color RRGGBB      base colour (Emacs default background)\n");
    for (size_t i = 0; i < NPARAMS; i++)
        fprintf(f, "  --%-10s %-7g %s\n", params[i].name, params[i].value, params[i].help);
    fprintf(f, "  --shader-dir DIR    where field.glsl and display.glsl live\n");
    fprintf(f, "  --time T            start time (animation units)\n");
    fprintf(f, "  --snapshot FILE     render one frame to a PPM and exit\n");
    fprintf(f, "  --size WxH          snapshot size (default 1280x720)\n");
    fprintf(f, "\nWhile running, \"NAME VALUE\" lines on stdin change settings (e.g. \"fps 5\").\n");
}

static void die(const char *msg) {
    fprintf(stderr, "azos-bg: %s\n", msg);
    exit(1);
}

static int parse_color(const char *s, float out[3]) {
    unsigned r, g, b;
    if (*s == '#') s++;
    if (strlen(s) != 6 || sscanf(s, "%2x%2x%2x", &r, &g, &b) != 3) return 0;
    out[0] = r / 255.0f;
    out[1] = g / 255.0f;
    out[2] = b / 255.0f;
    return 1;
}

/* Sets --color or a float setting; 0 if NAME is unknown or VALUE is bad. */
static int set_value(const char *name, const char *value) {
    if (!strcmp(name, "color")) return parse_color(value, base);
    for (size_t j = 0; j < NPARAMS; j++) {
        if (strcmp(name, params[j].name)) continue;
        char *end;
        float v = strtof(value, &end);
        if (end == value || *end) return 0;
        if ((!strcmp(name, "fps") && v < 0) || (!strcmp(name, "scale") && v < 1)) return 0;
        params[j].value = v;
        return 1;
    }
    return 0;
}

static void parse_args(int argc, char **argv) {
    for (int i = 1; i < argc; i++) {
        const char *a = argv[i];
        if (!strcmp(a, "-h") || !strcmp(a, "--help")) {
            usage(stdout);
            exit(0);
        }
        if (strncmp(a, "--", 2) || i + 1 >= argc) {
            usage(stderr);
            exit(2);
        }
        const char *k = a + 2, *v = argv[++i];
        char *end;
        if (!strcmp(k, "shader-dir")) {
            shader_dir = v;
        } else if (!strcmp(k, "snapshot")) {
            snapshot = v;
        } else if (!strcmp(k, "size")) {
            if (sscanf(v, "%dx%d", &snap_w, &snap_h) != 2) die("--size wants WxH");
        } else if (!strcmp(k, "time")) {
            t0 = strtod(v, &end);
            if (*end) die("--time wants a number");
        } else if (!set_value(k, v)) {
            fprintf(stderr, "azos-bg: bad option %s %s\n", a, v);
            usage(stderr);
            exit(2);
        }
    }
}

static void make_field_target(void);

/* Settings can also change while running: one "NAME VALUE" per line on
 * stdin (e.g. "fps 5"), same names as the command-line options. */
static char cmd_buf[512];
static size_t cmd_len;
static int stdin_open = 1;

static void read_commands(void) {
    ssize_t n = read(STDIN_FILENO, cmd_buf + cmd_len, sizeof cmd_buf - 1 - cmd_len);
    if (n <= 0) {
        if (n == 0 || errno != EINTR) stdin_open = 0; /* EOF: keep running */
        return;
    }
    cmd_len += n;
    cmd_buf[cmd_len] = 0;
    char *line = cmd_buf, *nl;
    while ((nl = strchr(line, '\n'))) {
        *nl = 0;
        char name[32], value[64];
        if (sscanf(line, "%31s %63s", name, value) == 2 && set_value(name, value)) {
            if (!strcmp(name, "scale")) make_field_target();
        } else if (*line) {
            fprintf(stderr, "azos-bg: ignoring \"%s\"\n", line);
        }
        line = nl + 1;
    }
    cmd_len = strlen(line);
    memmove(cmd_buf, line, cmd_len + 1);
    if (cmd_len == sizeof cmd_buf - 1) cmd_len = 0; /* overlong line: drop it */
}

/* ---- GL ---- */

/* Prepended to both shader files; shared uniforms and the colour mapping. */
static const char *header =
    "#version 300 es\n"
    "precision highp float;\n"
    "uniform vec2  res;\n"
    "uniform float t;\n"
    "uniform vec3  base;\n"
    "uniform float intensity, mode, octaves, freq, bands, contrast, linew;\n"
    "out vec4 o;\n"
    "// Darken a light base, lighten a dark one\n"
    "vec4 tint(float v) {\n"
    "  float dir = dot(base, vec3(0.299, 0.587, 0.114)) > 0.5 ? -1.0 : 1.0;\n"
    "  return vec4(clamp(base + dir * intensity * v, 0.0, 1.0), 1.0);\n"
    "}\n";

static char *read_file(const char *name) {
    char path[4096];
    snprintf(path, sizeof path, "%s/%s", shader_dir, name);
    FILE *f = fopen(path, "rb");
    if (!f) {
        fprintf(stderr, "azos-bg: %s: %s\n", path, strerror(errno));
        exit(1);
    }
    fseek(f, 0, SEEK_END);
    long n = ftell(f);
    rewind(f);
    char *s = malloc(n + 1);
    if (fread(s, 1, n, f) != (size_t)n) die("short read");
    s[n] = 0;
    fclose(f);
    return s;
}

static GLuint compile(GLenum type, const char *const *srcs, int n) {
    GLuint s = glCreateShader(type);
    glShaderSource(s, n, srcs, NULL);
    glCompileShader(s);
    GLint ok;
    glGetShaderiv(s, GL_COMPILE_STATUS, &ok);
    if (!ok) {
        char log[4096];
        glGetShaderInfoLog(s, sizeof log, NULL, log);
        fprintf(stderr, "azos-bg: shader compile failed:\n%s\n", log);
        exit(1);
    }
    return s;
}

static GLuint program(const char *extra, const char *file) {
    static const char *vs = "#version 300 es\nin vec2 a;\nvoid main() { gl_Position = vec4(a, 0, 1); }\n";
    char *body = read_file(file);
    const char *fs[] = {header, extra, body};
    GLuint p = glCreateProgram();
    glAttachShader(p, compile(GL_VERTEX_SHADER, &vs, 1));
    glAttachShader(p, compile(GL_FRAGMENT_SHADER, fs, 3));
    glBindAttribLocation(p, 0, "a");
    glLinkProgram(p);
    GLint ok;
    glGetProgramiv(p, GL_LINK_STATUS, &ok);
    if (!ok) die("shader link failed");
    free(body);
    return p;
}

static GLuint prog_field, prog_display;
static GLuint field_tex, field_fbo;
static int W, H, FW, FH;
static int have_float_target;

/* Low-res float texture the field pass renders into. Falls back to RGBA8
 * (coarser contours) when the driver can't render to half floats. */
static void make_field_target(void) {
    if (field_tex) {
        glDeleteTextures(1, &field_tex);
        glDeleteFramebuffers(1, &field_fbo);
    }
    FW = (int)fmaxf(1, roundf(W / param("scale")));
    FH = (int)fmaxf(1, roundf(H / param("scale")));
    glGenTextures(1, &field_tex);
    glBindTexture(GL_TEXTURE_2D, field_tex);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MIN_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_MAG_FILTER, GL_LINEAR);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_S, GL_CLAMP_TO_EDGE);
    glTexParameteri(GL_TEXTURE_2D, GL_TEXTURE_WRAP_T, GL_CLAMP_TO_EDGE);
    glGenFramebuffers(1, &field_fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, field_fbo);
    if (have_float_target) {
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA16F, FW, FH, 0, GL_RGBA, GL_HALF_FLOAT, NULL);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, field_tex, 0);
        if (glCheckFramebufferStatus(GL_FRAMEBUFFER) != GL_FRAMEBUFFER_COMPLETE) have_float_target = 0;
    }
    if (!have_float_target) {
        glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, FW, FH, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
        glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, field_tex, 0);
    }
    glBindFramebuffer(GL_FRAMEBUFFER, 0);
}

static void set_uniforms(GLuint p, int w, int h, float t) {
    glUseProgram(p);
    glUniform2f(glGetUniformLocation(p, "res"), w, h);
    glUniform1f(glGetUniformLocation(p, "t"), t);
    glUniform3fv(glGetUniformLocation(p, "base"), 1, base);
    for (size_t i = 0; i < NPARAMS; i++)
        glUniform1f(glGetUniformLocation(p, params[i].name), params[i].value);
}

static void draw(float t, GLuint target_fbo) {
    glBindFramebuffer(GL_FRAMEBUFFER, field_fbo);
    glViewport(0, 0, FW, FH);
    set_uniforms(prog_field, FW, FH, t);
    glDrawArrays(GL_TRIANGLES, 0, 3);

    glBindFramebuffer(GL_FRAMEBUFFER, target_fbo);
    glViewport(0, 0, W, H);
    set_uniforms(prog_display, W, H, t);
    glActiveTexture(GL_TEXTURE0);
    glBindTexture(GL_TEXTURE_2D, field_tex);
    glUniform1i(glGetUniformLocation(prog_display, "field"), 0);
    glDrawArrays(GL_TRIANGLES, 0, 3);
}

static void gl_setup(void) {
    const char *ext = (const char *)glGetString(GL_EXTENSIONS);
    have_float_target = ext && (strstr(ext, "GL_EXT_color_buffer_float") ||
                                strstr(ext, "GL_EXT_color_buffer_half_float"));
    prog_field = program("", "field.glsl");
    prog_display = program("uniform sampler2D field;\n", "display.glsl");

    static const float tri[] = {-1, -1, 3, -1, -1, 3};
    GLuint vbo, vao;
    glGenVertexArrays(1, &vao);
    glBindVertexArray(vao);
    glGenBuffers(1, &vbo);
    glBindBuffer(GL_ARRAY_BUFFER, vbo);
    glBufferData(GL_ARRAY_BUFFER, sizeof tri, tri, GL_STATIC_DRAW);
    glEnableVertexAttribArray(0);
    glVertexAttribPointer(0, 2, GL_FLOAT, GL_FALSE, 0, 0);
}

static void write_snapshot(void) {
    GLuint tex, fbo;
    glGenTextures(1, &tex);
    glBindTexture(GL_TEXTURE_2D, tex);
    glTexImage2D(GL_TEXTURE_2D, 0, GL_RGBA8, W, H, 0, GL_RGBA, GL_UNSIGNED_BYTE, NULL);
    glGenFramebuffers(1, &fbo);
    glBindFramebuffer(GL_FRAMEBUFFER, fbo);
    glFramebufferTexture2D(GL_FRAMEBUFFER, GL_COLOR_ATTACHMENT0, GL_TEXTURE_2D, tex, 0);
    draw(t0, fbo);
    unsigned char *px = malloc((size_t)W * H * 4);
    glReadPixels(0, 0, W, H, GL_RGBA, GL_UNSIGNED_BYTE, px);
    FILE *f = fopen(snapshot, "wb");
    if (!f) die("cannot write snapshot");
    fprintf(f, "P6\n%d %d\n255\n", W, H);
    for (int y = H - 1; y >= 0; y--)            /* GL rows run bottom-up */
        for (int x = 0; x < W; x++) fwrite(px + ((size_t)y * W + x) * 4, 1, 3, f);
    fclose(f);
    printf("azos-bg: wrote %s (%dx%d, %s field)\n", snapshot, W, H,
           have_float_target ? "half-float" : "8-bit");
}

/* ---- X ---- */

static Display *dpy;
static Window root, win;
static Atom cm_atom;

static int compositor_running(void) { return XGetSelectionOwner(dpy, cm_atom) != None; }

static void report_compositor(int on) {
    printf("%s\n", on ? "composited" : "uncomposited");
    fflush(stdout);
}

static double now(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return ts.tv_sec + ts.tv_nsec * 1e-9;
}

int main(int argc, char **argv) {
    parse_args(argc, argv);
    setvbuf(stdout, NULL, _IOLBF, 0);

    dpy = XOpenDisplay(NULL);
    if (!dpy) die("cannot open X display");
    int scr = DefaultScreen(dpy);
    root = RootWindow(dpy, scr);
    char cm_name[32];
    snprintf(cm_name, sizeof cm_name, "_NET_WM_CM_S%d", scr);
    cm_atom = XInternAtom(dpy, cm_name, False);

    EGLDisplay ed = eglGetDisplay((EGLNativeDisplayType)dpy);
    if (ed == EGL_NO_DISPLAY || !eglInitialize(ed, NULL, NULL)) die("eglInitialize failed");
    eglBindAPI(EGL_OPENGL_ES_API);
    EGLint cfg_attr[] = {EGL_SURFACE_TYPE, EGL_WINDOW_BIT, EGL_RENDERABLE_TYPE, EGL_OPENGL_ES3_BIT,
                         EGL_RED_SIZE, 8, EGL_GREEN_SIZE, 8, EGL_BLUE_SIZE, 8, EGL_NONE};
    EGLConfig cfg;
    EGLint ncfg;
    if (!eglChooseConfig(ed, cfg_attr, &cfg, 1, &ncfg) || ncfg < 1) die("no EGL config for GLES 3");
    EGLint vid;
    eglGetConfigAttrib(ed, cfg, EGL_NATIVE_VISUAL_ID, &vid);
    XVisualInfo tmpl = {.visualid = (VisualID)vid}, *vi;
    int nvi;
    vi = XGetVisualInfo(dpy, VisualIDMask, &tmpl, &nvi);
    if (!vi) die("no X visual for the EGL config");

    if (snapshot) {
        W = snap_w;
        H = snap_h;
    } else {
        W = DisplayWidth(dpy, scr);
        H = DisplayHeight(dpy, scr);
    }
    XSetWindowAttributes swa = {
        .override_redirect = True,
        .colormap = XCreateColormap(dpy, root, vi->visual, AllocNone),
        .border_pixel = 0,
        .background_pixel = 0,
    };
    win = XCreateWindow(dpy, root, 0, 0, W, H, 0, vi->depth, InputOutput, vi->visual,
                        CWOverrideRedirect | CWColormap | CWBorderPixel | CWBackPixel, &swa);
    XClassHint class = {.res_name = "azos-bg", .res_class = "azos-bg"};
    XSetClassHint(dpy, win, &class);
    Atom type = XInternAtom(dpy, "_NET_WM_WINDOW_TYPE", False);
    Atom desktop = XInternAtom(dpy, "_NET_WM_WINDOW_TYPE_DESKTOP", False);
    XChangeProperty(dpy, win, type, XA_ATOM, 32, PropModeReplace, (unsigned char *)&desktop, 1);
    /* Clicks go straight through to whatever is underneath (the root). */
    XserverRegion empty = XFixesCreateRegion(dpy, NULL, 0);
    XFixesSetWindowShapeRegion(dpy, win, ShapeInput, 0, 0, empty);
    XFixesDestroyRegion(dpy, empty);

    EGLint ctx_attr[] = {EGL_CONTEXT_CLIENT_VERSION, 3, EGL_NONE};
    EGLContext ctx = eglCreateContext(ed, cfg, EGL_NO_CONTEXT, ctx_attr);
    EGLSurface surf = eglCreateWindowSurface(ed, cfg, (EGLNativeWindowType)win, NULL);
    if (ctx == EGL_NO_CONTEXT || surf == EGL_NO_SURFACE || !eglMakeCurrent(ed, surf, surf, ctx))
        die("cannot create GLES 3 context");
    eglSwapInterval(ed, 0); /* we pace frames ourselves */
    gl_setup();
    make_field_target();

    if (snapshot) {
        write_snapshot();
        return 0;
    }

    /* Root resizes (RANDR), sibling restacks (to stay at the bottom) and
     * compositor start/stop. */
    XSelectInput(dpy, root, StructureNotifyMask | SubstructureNotifyMask);
    int xfixes_event, xfixes_error;
    if (!XFixesQueryExtension(dpy, &xfixes_event, &xfixes_error)) die("no XFixes");
    XFixesSelectSelectionInput(dpy, root, cm_atom,
                               XFixesSetSelectionOwnerNotifyMask | XFixesSelectionWindowDestroyNotifyMask |
                                   XFixesSelectionClientCloseNotifyMask);
    XMapWindow(dpy, win);
    XLowerWindow(dpy, win);

    int composited = compositor_running();
    int announced = 0; /* "composited" goes out after the first frame */
    if (!composited) report_compositor(0);

    double t = t0, last = now(), next = last;
    int redraw = 0; /* show a change (resize, new setting) even when frozen */
    for (;;) {
        while (XPending(dpy)) {
            XEvent ev;
            XNextEvent(dpy, &ev);
            if (ev.type == ConfigureNotify && ev.xconfigure.window == root) {
                if (ev.xconfigure.width != W || ev.xconfigure.height != H) {
                    W = ev.xconfigure.width;
                    H = ev.xconfigure.height;
                    XResizeWindow(dpy, win, W, H);
                    make_field_target();
                    redraw = 1;
                }
            } else if ((ev.type == ConfigureNotify && ev.xconfigure.window != win) ||
                       (ev.type == MapNotify && ev.xmap.window != win)) {
                XLowerWindow(dpy, win);
            } else if (ev.type == xfixes_event + XFixesSelectionNotify) {
                int on = compositor_running();
                if (on != composited) {
                    composited = on;
                    announced = 0;
                    if (!on) report_compositor(0);
                    last = next = now();
                }
            }
        }

        /* fps 0 freezes the picture, but there is always a first frame, and
         * a resize or setting change is still drawn (time doesn't move). */
        int running = param("fps") > 0;
        double period = running ? 1.0 / param("fps") : 1.0;
        double n = now();
        if (composited && (running ? n >= next : (!announced || redraw))) {
            double dt = running ? n - last : 0;
            if (dt > 2 * period) dt = period; /* resumed from SIGSTOP: no jump */
            t += dt * param("speed");
            last = n;
            draw((float)t, 0);
            eglSwapBuffers(ed, surf);
            redraw = 0;
            if (!announced) {
                report_compositor(1);
                announced = 1;
            }
            next += period;
            if (next < n) next = n + period;
            continue;
        }

        /* Sleep until the next frame, an X event or a command. Without a
         * compositor nothing shows through, so only events can wake us. */
        struct pollfd fds[2] = {{ConnectionNumber(dpy), POLLIN, 0}, {STDIN_FILENO, POLLIN, 0}};
        int timeout = composited && running ? (int)ceil((next - n) * 1000) : -1;
        if (poll(fds, stdin_open ? 2 : 1, timeout) > 0 && stdin_open &&
            (fds[1].revents & (POLLIN | POLLHUP | POLLERR))) {
            read_commands();
            redraw = 1;
            /* A higher fps (or unfreezing) takes effect now, not after the
             * old period; dt is clamped, so frozen time doesn't jump. */
            if (param("fps") > 0) {
                double p = 1.0 / param("fps");
                if (!running || next - now() > p) next = now() + p;
            }
        }
    }
}
