# NixOS module, for systems without home-manager. Same services as the home-manager module,
# installed as user units for `services.aix.user`; nothing runs as root.
# Use one of the two modules, not both.
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.aix;
  common = import ./units.nix {
    inherit lib pkgs cfg;
    pkg = self.packages.${pkgs.stdenv.hostPlatform.system}.aix;
    user = cfg.user;
    home = config.users.users.${cfg.user}.home;
  };
in
{
  options.services.aix = import ./options.nix { inherit lib; } // {
    user = lib.mkOption {
      type = lib.types.str;
      description = "User whose agent sessions aix controls. The services run as this user.";
    };
    tailscaleOperator = lib.mkOption {
      type = lib.types.bool;
      default = true;
      description = ''
        Make `user` the Tailscale operator, so `tailscale serve` can run as that user instead of
        root. Only applies when `services.tailscale.enable` is set.
      '';
    };
  };

  config = lib.mkIf cfg.enable {
    users.users.${cfg.user}.packages = common.packages;

    services.tailscale.extraSetFlags =
      lib.mkIf (cfg.tailscaleServe && cfg.tailscaleOperator && config.services.tailscale.enable)
        [ "--operator=${cfg.user}" ];

    # A NixOS module cannot write into the user's home, so aixd gets its settings from the
    # environment (a ~/.config/aix/config.toml still applies underneath).
    systemd.user.services = lib.mapAttrs
      (name: u: {
        description = u.description;
        after = u.after;
        wantedBy = [ "default.target" ];
        unitConfig.ConditionUser = cfg.user;
        environment = lib.mapAttrs (_: lib.mkForce) (
          u.env // lib.optionalAttrs (name == "aixd") { AIX_CONFIG_JSON = builtins.toJSON common.settings; }
        );
        serviceConfig = u.service;
      })
      common.units;
  };
}
