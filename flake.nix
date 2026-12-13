# B3 as a Nix flake.
#
#   NIXPKGS_ALLOW_UNFREE=1 nix run --impure github:DoDevo/B3 -- --check
#   NIXPKGS_ALLOW_UNFREE=1 nix build --impure .#default
#   nix develop
#
# The unfree flag is required because B3 is proprietary (see LICENSE:
# personal use, all rights reserved), and Nix refuses unfree packages
# by default. There is no flake.lock yet: the first `nix build` in a
# checkout generates one, and it should be committed so builds pin the
# exact nixpkgs revision below.
#
# B3 has zero runtime dependencies (standard library only), so this
# flake needs no dependency locking, no uv2nix-style machinery, and no
# vendored wheels: setuptools builds the package straight from
# pyproject.toml.
{
  description = "B3 - AI agent for Windows, Linux and Termux terminals";

  inputs = {
    nixpkgs.url = "github:NixOS/nixpkgs/nixos-25.05";
  };

  outputs =
    { self, nixpkgs }:
    let
      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];
      forAllSystems = nixpkgs.lib.genAttrs systems;
    in
    {
      packages = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
          inherit (pkgs) lib;
          python = pkgs.python312;
          b3 = python.pkgs.buildPythonApplication {
            pname = "b3";
            # Keep in step with [project] version in pyproject.toml;
            # the release workflow checks the tag against pyproject,
            # and docs/PACKAGING.md lists this as a bump step.
            version = "0.3.0";
            src = self;
            pyproject = true;
            build-system = [ python.pkgs.setuptools ];
            # Deliberately empty: B3 is standard-library only. If a
            # runtime dependency ever lands in pyproject.toml, add it
            # here in the same change or the Nix build will diverge.
            dependencies = [ ];
            # The unit suite runs in CI across Python versions and
            # platforms (.github/workflows/test.yml); the Nix sandbox
            # has no network or home directory for it.
            doCheck = false;
            pythonImportsCheck = [ "b3_agent" ];
            postInstall = ''
              ln -sf b3 "$out/bin/B3"
              install -d "$out/share/b3"
              for dir in skills locales catalog; do
                if [ -d "$dir" ]; then
                  cp -r "$dir" "$out/share/b3/"
                fi
              done
            '';
            meta = {
              description = "AI agent for Windows, Linux and Termux terminals - just type B3";
              homepage = "https://github.com/DoDevo/B3";
              license = lib.licenses.unfree;
              mainProgram = "b3";
              platforms = lib.platforms.unix;
            };
          };
        in
        {
          default = b3;
          inherit b3;
        }
      );

      apps = forAllSystems (system: {
        default = {
          type = "app";
          program = "${self.packages.${system}.default}/bin/b3";
        };
      });

      devShells = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        {
          default = pkgs.mkShell {
            packages = [
              pkgs.python312
              pkgs.git
              pkgs.just
            ];
            shellHook = ''
              echo "B3 dev shell: python $(python --version 2>&1), just $(just --version)"
              echo "Run: just test   (see justfile)"
            '';
          };
        }
      );

      checks = forAllSystems (system: {
        package = self.packages.${system}.default;
      });

      formatter = forAllSystems (
        system:
        let
          pkgs = import nixpkgs { inherit system; };
        in
        pkgs.nixpkgs-fmt
      );

      # `pkgs.b3` for consumers who prefer an overlay over a flake input
      # reference. The package itself is defined once, above.
      overlays.default = final: _prev: {
        b3 = self.packages.${final.system}.default;
      };

      # NixOS:  imports = [ inputs.b3.nixosModules.default ];
      #         programs.b3.enable = true;
      # B3 is an interactive CLI, not a daemon, so the module only
      # installs the package system-wide. Provider keys stay in the
      # user's environment / ~/.config, never in the Nix store.
      nixosModules.default =
        { config, lib, pkgs, ... }:
        let
          cfg = config.programs.b3;
        in
        {
          options.programs.b3 = {
            enable = lib.mkEnableOption "B3 AI agent";
            package = lib.mkOption {
              type = lib.types.package;
              default = self.packages.${pkgs.system}.default;
              description = "The B3 package to install.";
            };
          };
          config = lib.mkIf cfg.enable {
            environment.systemPackages = [ cfg.package ];
          };
        };

      # home-manager: imports = [ inputs.b3.homeManagerModules.default ];
      #               programs.b3.enable = true;
      homeManagerModules.default =
        { config, lib, pkgs, ... }:
        let
          cfg = config.programs.b3;
        in
        {
          options.programs.b3 = {
            enable = lib.mkEnableOption "B3 AI agent";
            package = lib.mkOption {
              type = lib.types.package;
              default = self.packages.${pkgs.system}.default;
              description = "The B3 package to install.";
            };
          };
          config = lib.mkIf cfg.enable {
            home.packages = [ cfg.package ];
          };
        };
    };
}
