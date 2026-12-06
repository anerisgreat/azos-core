# Animated background behind see-through Emacs frames. azos-bg draws a slowly
# morphing domain-warped fbm pattern (terraces + contour lines, a few percent
# off the Emacs background colour) in a full-screen window under everything.
# picom runs a colour-to-alpha shader on Emacs frames, so pixels at the
# background colour turn transparent and everything else keeps its look.
#
# This works with any Emacs build. Emacs' own alpha-background would need a
# 32-bit visual, which Lucid Emacs (nixpkgs' default) never picks and crashes
# on when forced (-xrm 'Emacs.visualClass: TrueColor-32' -> BadMatch).
#
# Emacs side (start/stop, the _AZOS_BG frame property the picom rule keys
# on, pausing while hidden or locked): "Animated background" in
# ../emacs/config.org.
#
# GL: azos-bg is a Nix-built EGL/GLES 3 program and picom a Nix-built GLX
# one, so both find the GPU driver through /run/opengl-driver. NixOS provides
# that (hardware.graphics); on other distros azos.genericLinux.enable does,
# once its non-nixos-gpu-setup command has been run with sudo.
{...}: {
  config.flake.overlayPkgs.azos-bg = pkgs:
    pkgs.stdenv.mkDerivation {
      pname = "azos-bg";
      version = "0.1.0";
      src = ./src;
      buildInputs = with pkgs; [libX11 libXext libXfixes libGL];
      buildPhase = ''
        runHook preBuild
        $CC -O2 -Wall -std=c11 -o azos-bg azos-bg.c \
          -DAZOS_BG_SHADER_DIR="\"$out/share/azos-bg\"" \
          -lX11 -lXext -lXfixes -lEGL -lGLESv2 -lm
        runHook postBuild
      '';
      installPhase = ''
        runHook preInstall
        install -Dm755 azos-bg $out/bin/azos-bg
        install -Dm644 -t $out/share/azos-bg field.glsl display.glsl
        runHook postInstall
      '';
      meta.mainProgram = "azos-bg";
    };

  config.flake.modules.homeManager.exwm = {
    lib,
    config,
    pkgs,
    ...
  }: let
    cfg = config.azos.exwm.background;
    num = default: description:
      lib.mkOption {
        inherit default description;
        type = lib.types.number;
      };

    elispNumber = v:
      if v == null
      then "nil"
      else toString v;

    # Option name -> azos-bg flag
    flags = {
      inherit (cfg) color intensity fps scale speed mode octaves freq bands contrast;
      linew = cfg.lineWidth;
    };
    command =
      [(lib.getExe pkgs.azos-bg)]
      ++ lib.concatLists (lib.mapAttrsToList (k: v: ["--${k}" (toString v)]) flags);

    channel = i: toString (lib.fromHexString (builtins.substring (2 * i) 2 cfg.color) / 255.0);
    # picom window shader: colour-to-alpha against the background colour.
    # Each pixel gets the smallest alpha that still reproduces it exactly
    # when blended over the key colour, so text stays opaque, the
    # background disappears, and faint faces (hl-line, region) stay faint.
    keyShader = pkgs.writeText "azos-bg-key.glsl" ''
      #version 330
      in vec2 texcoord;
      uniform sampler2D tex;
      vec4 default_post_processing(vec4 c);

      const vec3 key = vec3(${channel 0}, ${channel 1}, ${channel 2});

      vec4 window_shader() {
        vec4 c = texelFetch(tex, ivec2(texcoord), 0);
        vec3 d = c.rgb - key;
        // How far each channel can move from the key in d's direction
        vec3 room = mix(key, vec3(1.0) - key, step(0.0, d));
        vec3 r = abs(d) / max(room, vec3(1e-4));
        float a = max(max(r.r, r.g), r.b);
        a = a < 1.5 / 255.0 ? 0.0 : min(a, 1.0);
        // Premultiplied: c = a * fg + (1 - a) * key
        return default_post_processing(vec4(max(c.rgb - (1.0 - a) * key, 0.0), a) * c.a);
      }
    '';

    # No shadows or fading: only Emacs frames that Emacs has marked
    # (renderer running and composited) get the shader. Emacs' 24-bit
    # window has no alpha channel, so picom takes it for opaque and skips
    # repainting whatever is under it; the shader's transparent pixels then
    # show stale frames (old text smears). opacity < 1 makes picom paint
    # the background underneath.
    picomConf = pkgs.writeText "azos-picom.conf" ''
      backend = "glx";
      vsync = true;
      rules = (
        { match = "class_g = 'Emacs' && _AZOS_BG@ = 1"; shader = "${keyShader}"; opacity = 0.999; }
      );
    '';
  in {
    options.azos.exwm.background = {
      enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = ''
          Animated fbm background showing through Emacs frames (any Emacs
          build; needs a compositor, see `compositor`). The renderer pauses
          (SIGSTOP) while no Emacs window is on screen or the screen is
          locked via s-<f2>. M-x azos/exwm/bg-toggle stops and starts it.
        '';
      };
      autoStart = lib.mkOption {
        default = true;
        type = lib.types.bool;
        description = "Start the background when Emacs starts.";
      };
      compositor = lib.mkOption {
        default = true;
        type = lib.types.bool;
        description = ''
          Run picom (GLX backend, no shadows or fading) with the shader that
          makes Emacs frames see-through. If you turn this off, your own
          compositor needs an equivalent rule (see the picom settings here).
        '';
      };
      color = lib.mkOption {
        default = "ffffe0";
        example = "1e1e2e";
        type = lib.types.strMatching "[0-9a-fA-F]{6}";
        description = ''
          Base colour (RRGGBB): must be the Emacs default face's background
          (LightYellow is ffffe0). Pixels of exactly this colour in Emacs
          frames turn transparent.
        '';
      };
      intensity = num 0.07 "Largest step away from the base colour (0..1 per channel).";
      fps = num 30 ''
        Frames per second when the power state is unknown (no
        power-profiles-daemon / UPower). The main battery cost: each frame
        recomposites the whole screen (measured ~1.6-2.2 W at 30 fps).
      '';
      fpsByProfile = lib.mkOption {
        default = {
          performance = 30;
          balanced = 5;
          power-saver = 0;
        };
        type = lib.types.attrsOf lib.types.number;
        description = ''
          Frames per second for each power-profiles-daemon profile, applied
          live as the profile changes; 0 freezes the current frame (no GPU
          work at all). Profiles missing here use `fps`. Measured on battery:
          +2.6 W at 30 fps, +2.2 W at 15, +0.5 W at 5.
          NixOS: services.power-profiles-daemon.enable.
        '';
      };
      acFps = lib.mkOption {
        default = 30;
        type = lib.types.nullOr lib.types.number;
        description = ''
          Frames per second while on AC power (UPower's OnBattery is false),
          whatever the profile. null: follow fpsByProfile on AC too.
          NixOS: services.upower.enable.
        '';
      };
      batteryFps = lib.mkOption {
        default = null;
        example = 5;
        type = lib.types.nullOr lib.types.number;
        description = ''
          Frames per second on battery when no fpsByProfile entry applies,
          as on machines without power-profiles-daemon (say, with TLP).
          null: use `fps`.
        '';
      };
      scale = num 5 "The noise field renders at 1/scale resolution.";
      speed = num 0.005 "Animation time units per second.";
      mode = num 3 "0 soft, 1 terraces, 2 contour lines, 3 terraces + lines, 4 two-tone ink.";
      octaves = num 6 "fbm octaves.";
      freq = num 1.6 "Base noise frequency, per screen height.";
      bands = num 6 "Number of terrace steps / contour levels.";
      contrast = num 1.8 "Stretch of the field around 0.5 before banding.";
      lineWidth = num 1.2 "Contour line width in pixels.";
    };

    config = lib.mkIf (config.azos.suites.exwm.enable && cfg.enable) {
      home.packages = [pkgs.azos-bg];

      # Not home-manager's services.picom: it always writes old-style options
      # (opacity-rule, *-exclude, wintypes...), which picom 12+ ignores
      # alongside `rules` and warns about on every start.
      systemd.user.services.azos-picom = lib.mkIf cfg.compositor {
        Unit = {
          Description = "picom compositor (azos animated background)";
          After = ["graphical-session.target"];
          PartOf = ["graphical-session.target"];
        };
        Service = {
          ExecStart = "${lib.getExe pkgs.picom} --config ${picomConf}";
          Restart = "always";
          RestartSec = 3;
        };
        Install.WantedBy = ["graphical-session.target"];
      };

      home.file.".emacs.d/extra/azos-exwm-background.el".text = ''
        ;;; -*- lexical-binding: t; -*-
        ;; Generated by azos-core (suites/exwm/background).
        (setq azos/exwm/bg-command '(${lib.concatMapStringsSep " " builtins.toJSON command})
              azos/exwm/bg-fps-by-profile '(${lib.concatStrings (lib.mapAttrsToList (k: v: "(${builtins.toJSON k} . ${toString v})") cfg.fpsByProfile)})
              azos/exwm/bg-ac-fps ${elispNumber cfg.acFps}
              azos/exwm/bg-battery-fps ${elispNumber cfg.batteryFps}
              azos/exwm/bg-default-fps ${toString cfg.fps})
        ${lib.optionalString cfg.autoStart "(azos/exwm/bg-start)"}
      '';
    };
  };
}
