{
  description = "Task Tree: a task automation tool with incremental execution";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { self, nixpkgs }:
    let
      inherit (nixpkgs) lib;
      project = (lib.importTOML ./pyproject.toml).project;
      # nixpkgs no longer supports x86_64-darwin
      forAllSystems = f: lib.genAttrs
        [ "aarch64-darwin" "x86_64-linux" "aarch64-linux" ]
        (system: f nixpkgs.legacyPackages.${system});
    in {
      packages = forAllSystems (pkgs: {
        default = pkgs.python3Packages.buildPythonApplication {
          pname = project.name;
          version = project.version;
          pyproject = true;

          # Only what the wheel is built from, so that a change to anything
          # else, such as a test, does not cause a rebuild
          src = lib.fileset.toSource {
            root = ./.;
            fileset = lib.fileset.unions [
              ./LICENSE
              ./pyproject.toml
              ./schema/tasktree-schema.json
              ./src
            ];
          };

          build-system = [ pkgs.python3Packages.hatchling ];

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
