# B3 task runner. Install: https://github.com/casey/just#installation
# Run `just` with no arguments to list recipes.
#
# B3 needs no virtualenv and no installed dependencies (standard
# library only), so these recipes call the system Python directly.
# Override the interpreter when needed, e.g. on Windows:
#   $env:PYTHON = "py"; just test

set windows-shell := ["powershell.exe", "-NoLogo", "-Command"]

python := env_var_or_default("PYTHON", "python3")

# List available recipes
default:
    @just --list

[group("run")]
# Run B3 from this checkout, e.g. `just run --ask "hello"`
run *args:
    {{ python }} b3.py {{ args }}

[group("run")]
# Offline self-check (no provider call, no upgrade check)
doctor:
    {{ python }} b3.py --check --no-upgrade

[group("run")]
# Show detected platform details
platform:
    {{ python }} b3.py --platform

[group("dev")]
# Run the full unit test suite (same command as CI)
test:
    {{ python }} -m unittest discover -s tests -v

[group("dev")]
# Run one test module, e.g. `just test-one tests.test_memory`
test-one module:
    {{ python }} -m unittest {{ module }} -v

[group("dev")]
# Byte-compile every source file; catches syntax errors fast
compile:
    {{ python }} -m compileall -q b3.py b3_agent tests

[group("dev")]
# Print the package version from pyproject.toml
version:
    @{{ python }} -c "import tomllib; print(tomllib.load(open('pyproject.toml','rb'))['project']['version'])"

[group("packaging")]
# Build a wheel into dist/ (build isolation fetches setuptools)
wheel:
    {{ python }} -m pip wheel . --no-deps --wheel-dir dist

[group("packaging")]
# Build the Docker image (tag: b3:dev)
docker-build:
    docker build --build-arg B3_VERSION=dev -t b3:dev .

[group("packaging")]
# Run B3 in Docker Compose, e.g. `just compose-run --check`
compose-run *args:
    docker compose run --rm b3 {{ args }}

[group("packaging")]
# Validate both compose files render (Windows file as override)
compose-check:
    docker compose -f docker-compose.yml config --quiet
    docker compose -f docker-compose.yml -f docker-compose.windows.yml config --quiet

[group("packaging")]
# Build the Nix package (unfree: B3 is proprietary, see LICENSE)
nix-build:
    NIXPKGS_ALLOW_UNFREE=1 nix build --impure .#default

[group("packaging")]
# Format flake.nix with the flake's formatter
nix-fmt:
    nix fmt

[unix]
[group("dev")]
# Remove build artifacts and caches
clean:
    rm -rf dist build *.egg-info
    find . -name __pycache__ -type d -prune -exec rm -rf {} +

[windows]
[group("dev")]
# Remove build artifacts and caches
clean:
    Remove-Item -Recurse -Force -ErrorAction SilentlyContinue dist, build
    Get-ChildItem -Recurse -Directory -Filter __pycache__ | Remove-Item -Recurse -Force


[group("packaging")]
# Build the sdist into dist/ (needs the `build` package: pip install build)
sdist:
    {{ python }} -m build --sdist --outdir dist

[group("packaging")]
# Build wheel + sdist, mirroring the release artifacts (no signing)
dist: wheel sdist
