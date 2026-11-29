# Phone remote for Claude Code: a paired phone's microphone feeds Claude
# Code's own /voice dictation in a chosen session, with no window focus
# involved. The hub (a user service) serves the phone page over HTTPS with
# a self-signed certificate, and while the phone talks runs a PipeWire
# virtual microphone ("Phone mic"), makes it the default input, plays the
# phone's audio into it, and taps Space in the session's Emacs buffer
# (voice mode tap starts and stops dictation). All user-level, so it works
# the same on NixOS and on Debian; a NixOS firewall must open the port.
{...}: {
  config.flake.modules.homeManager.editor = {
    lib,
    config,
    pkgs,
    ...
  }: let
    cfg = config.azos.claude.phoneRemote;
    python = pkgs.python3.withPackages (ps: [ps.aiohttp]);
    client = pkgs.writers.writePython3Bin "azos-phone-remote" {flakeIgnore = ["E501"];} (
      builtins.replaceStrings ["@qrencode@"] ["${pkgs.qrencode}/bin/qrencode"]
      (builtins.readFile ./client.py)
    );
  in {
    options.azos.claude.phoneRemote = {
      enable = lib.mkOption {
        default = false;
        example = true;
        type = lib.types.bool;
        description = ''
          The phone remote: a paired phone's microphone drives Claude Code's
          /voice dictation in a chosen Emacs (claude-code-ide) session. Pair
          with `azos-phone-remote pair`. Turns on voice mode tap.
        '';
      };
      port = lib.mkOption {
        default = 8765;
        type = lib.types.port;
        description = "HTTPS port the phone connects to.";
      };
    };

    config = lib.mkIf config.azos.claude.enable (lib.mkMerge [
      (lib.mkIf cfg.enable {
        azos.claude.voice.enable = lib.mkDefault true;
        home.packages = [client];

        systemd.user.services.azos-phone-remote = {
          Unit.Description = "Phone remote hub for Claude Code voice";
          Service = {
            ExecStart = "${python}/bin/python3 -I ${./hub.py} %S/azos-phone-remote %t/azos-phone-remote/hub.sock ${toString cfg.port} ${./page.html}";
            Environment = [
              "AZOS_EMACSCLIENT=${config.programs.emacs.finalPackage}/bin/emacsclient"
              "AZOS_OPENSSL=${pkgs.openssl}/bin/openssl"
              "AZOS_PW_CAT=${pkgs.pipewire}/bin/pw-cat"
              "AZOS_PW_DUMP=${pkgs.pipewire}/bin/pw-dump"
              "AZOS_WPCTL=${pkgs.wireplumber}/bin/wpctl"
            ];
            Restart = "on-failure";
            RestartSec = 5;
          };
          Install.WantedBy = ["default.target"];
        };
      })

      {
        # An earlier version pushed prompts through a Claude Code channel;
        # remove its MCP server and hooks from installs that had it.
        home.activation.removePhoneRemoteChannel = lib.hm.dag.entryAfter ["writeBoundary"] ''
          CLAUDE_JSON="$HOME/.claude.json"
          if [ -f "$CLAUDE_JSON" ]; then
            tmp=$(mktemp)
            ${pkgs.jq}/bin/jq 'del(.mcpServers["phone-remote"]?)' \
              "$CLAUDE_JSON" > "$tmp" && mv "$tmp" "$CLAUDE_JSON"
          fi
          SETTINGS_JSON="$HOME/.claude/settings.json"
          if [ -f "$SETTINGS_JSON" ]; then
            tmp=$(mktemp)
            ${pkgs.jq}/bin/jq '
              def ours: any(.hooks[]?; (.command // "") | contains("azos-phone-remote"));
              if .hooks then
                .hooks |= with_entries(.value |= map(select(ours | not)))
                | .hooks |= with_entries(select(.value != []))
              else . end
            ' "$SETTINGS_JSON" > "$tmp" && mv "$tmp" "$SETTINGS_JSON"
          fi
        '';
      }
    ]);
  };
}
