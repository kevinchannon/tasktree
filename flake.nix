{
  description = "Task Tree: a task automation tool with incremental execution";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      project = (lib.importTOML ./pyproject.toml).project;

      # A release's sdist has its real version in pyproject.toml. Anything else
      # has the placeholder, and names its commit instead: Nix tells a flake its
      # commit, but not its tag. Uncommitted changes add "-dirty" to it, which
      # Python's normal form for a version spells ".dirty".
      placeholder = "0.0.0.dev0+local";
      commit = self.shortRev or self.dirtyShortRev or null;
      version =
        if project.version == placeholder && commit != null
        then "0.0.0.dev0+g${lib.replaceStrings [ "-" ] [ "." ] commit}"
        else project.version;

      # nixpkgs no longer supports x86_64-darwin
      forAllSystems = f: lib.genAttrs
        [ "aarch64-darwin" "x86_64-linux" "aarch64-linux" ]
        (system: f nixpkgs.legacyPackages.${system});
    in {
      packages = forAllSystems (pkgs: {
        default = pkgs.python3Packages.buildPythonApplication {
          pname = project.name;
          inherit version;
          pyproject = true;
          src = ./.;

          # tt reports the version that its wheel was built with
          postPatch = ''
            substituteInPlace pyproject.toml \
              --replace-fail 'version = "${project.version}"' 'version = "${version}"'
          '';

          build-system = with pkgs.python3Packages; [
            hatchling
            hatch-fancy-pypi-readme
          ];

          # Keep in step with the dependencies in pyproject.toml
          dependencies = with pkgs.python3Packages; [
            click
            colorama
            jinja2
            jsonschema
            lsprotocol
            pathspec
            platformdirs
            pygls
            pyyaml
            rich
            tree-sitter
            tree-sitter-yaml
            typer
          ];

          pythonImportsCheck = [ "tasktree" "tasktree.lsp.server" ];

          meta = {
            description = project.description;
            homepage = "https://github.com/kevinchannon/tasktree";
            license = lib.licenses.mit;
            mainProgram = "tt";
          };
        };
      });
    };
}
