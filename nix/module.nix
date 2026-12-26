self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.aix;
  pkg = self.packages.${pkgs.stdenv.hostPlatform.system}.aix;
  settings = {
    inherit (cfg) port roots;
    allowed_logins = cfg.allowedLogins;
    allowed_tags = cfg.allowedTags;
    herdr_session = cfg.herdrSession;
  } // cfg.extraSettings;
  # herdr starts at boot, before the desktop: panes would get no WAYLAND_DISPLAY/DISPLAY
  # and agents couldn't read the clipboard (pasting an image: "no image in clipboard").
  # herdr runs $SHELL for each pane; this takes the display variables from the user
  # manager at that moment, then runs the user's real login shell.
  paneShell = pkgs.writeShellScript "aix-pane-shell" ''
    while IFS= read -r l; do
      case "$l" in
        WAYLAND_DISPLAY=*|DISPLAY=*|XDG_SESSION_TYPE=*|XDG_CURRENT_DESKTOP=*) export "$l" ;;
      esac
    done < <(systemctl --user show-environment 2>/dev/null)
    real=$(getent passwd "$(id -un)" | cut -d: -f7)
    [ -x "$real" ] || real=/bin/sh
    export SHELL="$real"
    exec "$real" "$@"
  '';
  userPath = lib.concatStringsSep ":" [
    "/run/wrappers/bin"
    "/etc/profiles/per-user/${cfg.user}/bin"
    "/home/${cfg.user}/.nix-profile/bin"
    "/run/current-system/sw/bin"
  ];
in
{
  options.services.aix = {
    enable = lib.mkEnableOption "aix daemon (phone control of claude / codex / agy over Tailscale)";
    user = lib.mkOption {
      type = lib.types.str;
      description = "User whose agent sessions aix controls. The services run as this user.";
    };
    port = lib.mkOption { type = lib.types.port; default = 7878; };
    roots = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ "~/Documents" "~/Downloads" ];
      description = "Folders the phone may browse and start sessions in.";
    };
    allowedLogins = lib.mkOption {
      type = lib.types.listOf lib.types.str;
      default = [ ];
      example = [ "you@example.com" ];
      description = "Tailscale logins allowed through `tailscale serve` (empty = any login on the tailnet; a paired device token is always required).";
    };
    allowedTags = lib.mkOption {
      type = lib.types.listOf (lib.types.strMatching "tag:[A-Za-z0-9-]+");
      default = [ ];
      example = [ "tag:mobile" ];
      description = ''
        Tagged tailnet devices allowed in. `tailscale serve` sends no user login for tagged
        devices, so aixd identifies them with `tailscale whois` and requires one of these tags.
        Empty = tagged devices are refused. A paired device token is always required too.
      '';
    };
    herdrSession = lib.mkOption { type = lib.types.str; default = ""; description = "herdr named session (\"\" = default)."; };
    runHerdrServer = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Run `herdr server` as a user service so sessions exist without a terminal open.";
    };
    tailscaleServe = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Expose the daemon on the tailnet (HTTPS 443) with `tailscale serve`. Needs HTTPS certificates enabled for the tailnet.";
    };
    httpsPort = lib.mkOption { type = lib.types.port; default = 443; };
    voiceTools = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = "Install sox and pactl for the user (claude's /voice records with SoX; aix routes the phone mic with pactl).";
    };
    extraSettings = lib.mkOption { type = lib.types.attrs; default = { }; description = "Extra config.toml keys (as JSON)."; };
  };

  config = lib.mkIf cfg.enable {
    users.users.${cfg.user}.packages = [ pkg ] ++ lib.optionals cfg.voiceTools [ pkgs.sox pkgs.pulseaudio ];

    systemd.user.services.herdr-server = lib.mkIf cfg.runHerdrServer {
      description = "herdr server (agent terminal multiplexer)";
      wantedBy = [ "default.target" ];
      unitConfig.ConditionUser = cfg.user;
      environment.PATH = lib.mkForce userPath;
      environment.SHELL = "${paneShell}";
      serviceConfig = {
        ExecStart = "${pkgs.herdr}/bin/herdr ${lib.optionalString (cfg.herdrSession != "") "--session ${cfg.herdrSession} "}server";
        Restart = "on-failure";
        # never kill the panes' processes when only the server restarts on update
        KillMode = "mixed";
      };
    };

    systemd.user.services.aixd = {
      description = "aix daemon";
      wantedBy = [ "default.target" ];
      after = lib.optional cfg.runHerdrServer "herdr-server.service";
      unitConfig.ConditionUser = cfg.user;
      environment = {
        PATH = lib.mkForce userPath;
        AIX_CONFIG_JSON = builtins.toJSON settings;
      };
      serviceConfig = {
        ExecStart = "${pkg}/bin/aixd serve";
        Restart = "always";
        RestartSec = 2;
      };
    };

    systemd.services.aix-tailscale-serve = lib.mkIf cfg.tailscaleServe {
      description = "Expose aix on the tailnet (tailscale serve)";
      wantedBy = [ "multi-user.target" ];
      after = [ "tailscaled.service" ];
      wants = [ "tailscaled.service" ];
      serviceConfig = {
        Type = "oneshot";
        RemainAfterExit = true;
        ExecStart = "${pkgs.tailscale}/bin/tailscale serve --bg --https=${toString cfg.httpsPort} http://127.0.0.1:${toString cfg.port}";
        ExecStop = "${pkgs.tailscale}/bin/tailscale serve --https=${toString cfg.httpsPort} off";
      };
    };
  };
}
