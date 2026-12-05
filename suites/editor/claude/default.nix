# Claude Code: the CLI with azos' org-roam memory and skills, and in Emacs
# claude-code-ide (the real CLI in vterm, bridged to Emacs over MCP) on the
# M-o a keys and the tab-bar session squares that agent-shell had.
# agent-shell stays installed (M-x agent-shell) and starts Claude Code too.
{...}: {
  config.flake.modules.homeManager.editor = {
    lib,
    config,
    pkgs,
    ...
  }: let
    cfg = config.azos.claude;
  in {
    options.azos.claude = {
      enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = "Claude Code, with the claude backends of agent-memory and agent-skills.";
      };
      agentShellDefault = lib.mkOption {
        default = cfg.enable;
        defaultText = lib.literalExpression "config.azos.claude.enable";
        type = lib.types.bool;
        description = "Make agent-shell start Claude Code instead of asking which agent to use.";
      };
      voice.enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = ''
          Turn on Claude Code's voice dictation in tap mode (Space starts and
          stops recording) in ~/.claude/settings.json, rather than with
          /voice. Only those keys are set; turning this off leaves them.
        '';
      };
      theme.enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = ''
          A Claude Code theme matching Emacs (the built-in light theme with
          LightYellow and Emacs' diff, region and link colours), installed
          as ~/.claude/themes/emacs.json and selected in settings.json.
          Claude Code reloads ~/.claude/themes/ live, but only if the folder
          existed when it started.
        '';
      };
      ctrlEnterSubmit.enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = ''
          In Claude Code, Enter inserts a newline and Ctrl+Enter submits
          (also in the slash-command menu). Installs
          ~/.claude/keybindings.json, replacing a hand-made one. vterm
          can't tell C-RET from RET, so in claude-code-ide sessions Emacs
          sends alt+enter for C-RET, which is bound to submit too.
        '';
      };
      teams.enable = lib.mkOption {
        default = cfg.enable;
        defaultText = lib.literalExpression "config.azos.claude.enable";
        type = lib.types.bool;
        description = ''
          Claude Code's experimental agent teams: a session can start named
          teammates that message each other and share a task list. They run
          in-process, in the lead's own terminal (its agent panel), not in
          tmux panes. Sets CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS ("0" when
          off) and teammateMode in ~/.claude/settings.json.
        '';
      };
      ide.enable = lib.mkOption {
        default = cfg.enable;
        defaultText = lib.literalExpression "config.azos.claude.enable";
        type = lib.types.bool;
        description = ''
          claude-code-ide in Emacs: M-o a s/S/i open, switch between and
          drive Claude Code sessions, whose states show as squares in the tab
          bar (replacing agent-shell's there). C-u M-o a s starts a new
          session in a worktree of its own.
        '';
      };
    };

    options.azos.claude.ide.sideWindow = lib.mkOption {
      default = false;
      example = true;
      type = lib.types.bool;
      description = ''
        Show Claude Code sessions in claude-code-ide's dedicated side window.
        Off, they open in ordinary windows like other buffers.
      '';
    };

    config = lib.mkMerge [
      (lib.mkIf cfg.enable {
        home.packages = with pkgs; [claude-code claude-agent-acp];
        azos.agent-memory.backends.claude.enable = lib.mkDefault true;
        azos.agent-skills.backends.claude.enable = lib.mkDefault true;
      })

      (lib.mkIf (cfg.enable && cfg.voice.enable) {
        # /voice writes both the voice object and the older voiceEnabled
        # (Claude Code reads voice.enabled first), so set both the same way.
        home.activation.claudeVoice = lib.hm.dag.entryAfter ["writeBoundary"] ''
          SETTINGS_JSON="$HOME/.claude/settings.json"
          [ -f "$SETTINGS_JSON" ] || echo '{}' > "$SETTINGS_JSON"
          tmp=$(mktemp)
          ${pkgs.jq}/bin/jq '.voice.enabled = true | .voice.mode = "tap" | .voiceEnabled = true' \
            "$SETTINGS_JSON" > "$tmp" && mv "$tmp" "$SETTINGS_JSON"
        '';
      })

      (lib.mkIf (cfg.enable && cfg.ctrlEnterSubmit.enable) {
        home.file.".claude/keybindings.json" = {
          # Replaces a hand-made file once, instead of failing the switch.
          force = true;
          text = builtins.toJSON {
            "$schema" = "https://www.schemastore.org/claude-code-keybindings.json";
            "$docs" = "https://code.claude.com/docs/en/keybindings";
            bindings = [
              {
                context = "Chat";
                bindings = {
                  enter = "chat:newline";
                  "alt+enter" = "chat:submit"; # what Emacs sends for C-RET
                  "ctrl+enter" = "chat:submit"; # terminals that report it
                };
              }
              {
                # chat:submit is a no-op while the slash-command menu is open,
                # and the Chat enter binding would swallow the menu's own
                # Enter. Must come after Chat: the last matching binding wins.
                context = "Autocomplete";
                bindings = {
                  enter = "autocomplete:accept";
                  "alt+enter" = "autocomplete:accept";
                  "ctrl+enter" = "autocomplete:accept";
                };
              }
            ];
          };
        };
      })

      (lib.mkIf cfg.enable {
        home.activation.claudeTeams = lib.hm.dag.entryAfter ["writeBoundary"] ''
          SETTINGS_JSON="$HOME/.claude/settings.json"
          [ -f "$SETTINGS_JSON" ] || echo '{}' > "$SETTINGS_JSON"
          tmp=$(mktemp)
          ${pkgs.jq}/bin/jq ${
            if cfg.teams.enable
            then "'.env.CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = \"1\" | .teammateMode = \"in-process\"'"
            else "'.env.CLAUDE_CODE_EXPERIMENTAL_AGENT_TEAMS = \"0\"'"
          } "$SETTINGS_JSON" > "$tmp" && mv "$tmp" "$SETTINGS_JSON"
        '';
      })

      (lib.mkIf (cfg.enable && cfg.theme.enable) {
        home.file.".claude/themes/emacs.json" = {
          source = ./theme/emacs.json;
          # Replaces a hand-written copy, if there is one.
          force = true;
        };

        # settings.json is also written by Claude Code and other activation
        # steps, so set just the key.
        home.activation.claudeTheme = lib.hm.dag.entryAfter ["writeBoundary"] ''
          SETTINGS_JSON="$HOME/.claude/settings.json"
          [ -f "$SETTINGS_JSON" ] || echo '{}' > "$SETTINGS_JSON"
          tmp=$(mktemp)
          ${pkgs.jq}/bin/jq '.theme = "custom:emacs"' "$SETTINGS_JSON" > "$tmp" \
            && mv "$tmp" "$SETTINGS_JSON"
        '';
      })

      (lib.mkIf (cfg.enable && config.azos.emacs.enable) {
        home.file.".emacs.d/extra/azos-claude.el".text = lib.concatStringsSep "\n" ([
            ";;; -*- lexical-binding: t; -*-"
            ";; Generated by azos-core (suites/editor/claude)."
          ]
          ++ lib.optional cfg.agentShellDefault "(setq agent-shell-preferred-agent-config 'claude-code)"
          ++ lib.optional cfg.speak.enable "(setq azos/claude/speak-enabled t)"
          ++ lib.optional cfg.ctrlEnterSubmit.enable "(setq azos/claude/ctrl-enter-submit t)"
          ++ lib.optional (!cfg.ide.sideWindow) "(setq claude-code-ide-use-side-window nil)"
          ++ [""]);
      })

      (lib.mkIf (cfg.ide.enable && config.azos.emacs.enable) {
        # The CLI status line set up in emacs/config.org uses jq.
        home.packages = [pkgs.jq];
        # Session worktrees (C-u M-o a s, workplate dispatch) and per-repo
        # local Claude settings.
        programs.git.ignores = [".claude/worktrees/" "**/.claude/settings.local.json"];
        azos.emacs.pkgs = [pkgs.azos-emacs-claude];
        azos.emacs.enabledSuites = ["azos-emacs-claude"];
      })
    ];
  };
}
