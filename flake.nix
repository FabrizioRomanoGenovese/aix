{
  description = "aix: drive claude / codex / agy sessions (in herdr) from your phone over Tailscale";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixos-unstable";

  outputs = { self, nixpkgs }:
    let
      systems = [ "x86_64-linux" "aarch64-linux" ];
      forAll = f: nixpkgs.lib.genAttrs systems (system: f nixpkgs.legacyPackages.${system});
    in
    {
      packages = forAll (pkgs:
        let
          runtimeDeps = with pkgs; [
            herdr
            tailscale
            qrencode
            fzf
            jq
            curl
            ffmpeg-headless
            whisper-cpp
            pulseaudio # pactl / pacat: phone mic → PipeWire virtual source
          ];

          aixd = pkgs.python3Packages.buildPythonApplication {
            pname = "aixd";
            version = "0.1.0";
            pyproject = true;
            src = ./server;
            build-system = [ pkgs.python3Packages.setuptools ];
            dependencies = [ pkgs.python3Packages.aiohttp ];
            nativeCheckInputs = with pkgs.python3Packages; [ pytestCheckHook pytest-aiohttp pytest-asyncio ];
            makeWrapperArgs = [ "--suffix" "PATH" ":" (pkgs.lib.makeBinPath runtimeDeps) ];
            meta.mainProgram = "aixd";
          };

          aix = pkgs.stdenvNoCC.mkDerivation {
            pname = "aix";
            version = "0.1.0";
            src = ./.;
            nativeBuildInputs = [ pkgs.makeWrapper ];
            installPhase = ''
              install -Dm755 aix $out/bin/aix
              wrapProgram $out/bin/aix --suffix PATH : ${pkgs.lib.makeBinPath ([ aixd ] ++ runtimeDeps)}
              ln -s ${aixd}/bin/aixd $out/bin/aixd
              ln -s ${aixd}/bin/aix-remote $out/bin/aix-remote
            '';
            meta.mainProgram = "aix";
          };
        in
        {
          inherit aixd aix;
          default = aix;
        });

      apps = forAll (pkgs: {
        # Impure on purpose: gradle downloads its dependencies. Mirrors gate_door_apk/build-nix.sh.
        build-apk = {
          type = "app";
          program = toString (pkgs.writeShellScript "aix-build-apk" ''
            set -euo pipefail
            repo="''${AIX_REPO:-$PWD}"
            [ -f "$repo/android/build-nix.sh" ] || { echo "run from the aix repo (or set AIX_REPO)"; exit 1; }
            exec "$repo/android/build-nix.sh" "$@"
          '');
        };
      });

      devShells = forAll (pkgs: {
        default = pkgs.mkShell {
          packages = with pkgs; [
            (python3.withPackages (ps: with ps; [ aiohttp pytest pytest-aiohttp pytest-asyncio ]))
            herdr
            qrencode
            pulseaudio
            espeak-ng # synthetic speech for voice tests
            sox
            ffmpeg-headless
          ];
        };
      });

      # Same services either way, all as your user (nothing needs root): use one of the two.
      nixosModules.default = import ./nix/nixos-module.nix self;
      homeManagerModules.default = import ./nix/home-manager-module.nix self;
    };
}
