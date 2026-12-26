# Options shared by the NixOS module (nixosModules.default) and the home-manager module
# (homeManagerModules.default). Both appear as `services.aix`.
{ lib }:
{
  enable = lib.mkEnableOption "aix daemon (phone control of claude / codex / agy over Tailscale)";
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
    description = ''
      Expose the daemon on the tailnet (HTTPS 443) with `tailscale serve`, run as your user. Needs
      HTTPS certificates enabled for the tailnet, and your user to be the Tailscale operator
      (the NixOS module can set that: `tailscaleOperator`).
    '';
  };
  httpsPort = lib.mkOption { type = lib.types.port; default = 443; };
  voiceTools = lib.mkOption {
    type = lib.types.bool;
    default = true;
    description = "Install sox and pactl for the user (claude's /voice records with SoX; aix routes the phone mic with pactl).";
  };
  extraSettings = lib.mkOption { type = lib.types.attrs; default = { }; description = "Extra config.toml keys."; };
}
