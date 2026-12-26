# home-manager module: everything runs as your user, nothing needs root.
self:
{ config, lib, pkgs, ... }:

let
  cfg = config.services.aix;
  common = import ./units.nix {
    inherit lib pkgs cfg;
    pkg = self.packages.${pkgs.stdenv.hostPlatform.system}.aix;
    user = config.home.username;
    home = config.home.homeDirectory;
  };
in
{
  options.services.aix = import ./options.nix { inherit lib; };

  config = lib.mkIf cfg.enable {
    home.packages = common.packages;

    # Read by both aixd and the aix CLI.
    xdg.configFile."aix/config.toml".source = (pkgs.formats.toml { }).generate "aix-config.toml" common.settings;

    systemd.user.services = lib.mapAttrs
      (_: u: {
        Unit = { Description = u.description; } // lib.optionalAttrs (u.after != [ ]) { After = u.after; };
        Service = u.service // lib.optionalAttrs (u.env != { }) {
          Environment = lib.mapAttrsToList (k: v: "${k}=${v}") u.env;
        };
        Install.WantedBy = [ "default.target" ];
      })
      common.units;
  };
}
