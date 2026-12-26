# What both modules run: the user services and aixd's settings, in one neutral form that
# each module maps onto its own syntax, so the two cannot drift apart.
#   units.<name> = { description; after; env (attrs); service (systemd [Service] keys); }
{ lib, pkgs, cfg, pkg, user, home }:

let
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

  # tailscale can be stopped, logged out or still connecting (boot, `tailscale down`, no
  # network). `tailscale serve` fails then, so wait until it is up instead of failing the unit.
  serveUp = pkgs.writeShellScript "aix-tailscale-serve-up" ''
    ts=${pkgs.tailscale}/bin/tailscale
    until [ "$($ts status --json 2>/dev/null | ${pkgs.jq}/bin/jq -r '.BackendState // empty')" = Running ] \
          && $ts serve --bg --https=${toString cfg.httpsPort} http://127.0.0.1:${toString cfg.port}; do
      ${pkgs.coreutils}/bin/sleep 5
    done
  '';

  userPath = lib.concatStringsSep ":" [
    "/run/wrappers/bin"
    "/etc/profiles/per-user/${user}/bin"
    "${home}/.nix-profile/bin"
    "/run/current-system/sw/bin"
  ];
in
{
  inherit settings;
  packages = [ pkg ] ++ lib.optionals cfg.voiceTools [ pkgs.sox pkgs.pulseaudio ];

  units =
    lib.optionalAttrs cfg.runHerdrServer {
      herdr-server = {
        description = "herdr server (agent terminal multiplexer)";
        after = [ ];
        env = { PATH = userPath; SHELL = "${paneShell}"; };
        service = {
          ExecStart = "${pkgs.herdr}/bin/herdr ${lib.optionalString (cfg.herdrSession != "") "--session ${cfg.herdrSession} "}server";
          Restart = "on-failure";
          # never kill the panes' processes when only the server restarts on update
          KillMode = "mixed";
        };
      };
    }
    // {
      aixd = {
        description = "aix daemon";
        after = lib.optional cfg.runHerdrServer "herdr-server.service";
        env = { PATH = userPath; };
        service = {
          ExecStart = "${pkg}/bin/aixd serve";
          Restart = "always";
          RestartSec = 2;
        };
      };
    }
    // lib.optionalAttrs cfg.tailscaleServe {
      aix-tailscale-serve = {
        description = "Expose aix on the tailnet (tailscale serve)";
        after = [ ];
        env = { };
        service = {
          # not oneshot: it may wait for tailscale indefinitely, which must not block login or a
          # rebuild. It stays "active (exited)" once serve is set up.
          Type = "simple";
          RemainAfterExit = true;
          ExecStart = "${serveUp}";
          # "-": ignore failure (tailscale may be down by then)
          ExecStop = "-${pkgs.tailscale}/bin/tailscale serve --https=${toString cfg.httpsPort} off";
        };
      };
    };
}
