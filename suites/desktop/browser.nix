{...}: {
  config.flake.modules.homeManager.desktop = {
    lib,
    config,
    pkgs,
    ...
  }: {
    options.azos.browser.enable = lib.mkOption {
      default = true;
      type = lib.types.bool;
    };
    config = lib.mkIf (config.azos.suites.desktop.enable && config.azos.browser.enable) {
      home.packages = with pkgs; [qutebrowser];
      programs.chromium = {
        enable = true;
        package = pkgs.chromium;
        extensions = [
          {id = "hfjbmagddngcpeloejdejnfgbamkjaeg";} # Vimium-C
          {id = "fcoeoabgfenejglbffodgkkbkcdhcgfn";} # Claude in Chrome
        ];
      };
      # A normal window per link, not --app: app windows have no tab strip or
      # toolbar, so Claude in Chrome can't be handed their tabs.
      xdg.desktopEntries.chromium-window = {
        name = "Chromium (New Window)";
        exec = "chromium --new-window %U";
        icon = "chromium";
        categories = ["Network" "WebBrowser"];
        mimeType = ["x-scheme-handler/http" "x-scheme-handler/https" "text/html"];
      };

      xdg.mimeApps = {
        enable = true;
        defaultApplications = {
          "x-scheme-handler/http" = "chromium-window.desktop";
          "x-scheme-handler/https" = "chromium-window.desktop";
          "text/html" = "chromium-window.desktop";
        };
      };
    };
  };
}
