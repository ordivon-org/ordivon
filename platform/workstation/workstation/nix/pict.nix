# PICT is not yet packaged by this locked nixpkgs. Use the upstream CMake build.
pkgs: pkgs.stdenv.mkDerivation {
  pname = "pict";
  version = "3.7.4";
  src = pkgs.fetchFromGitHub {
    owner = "microsoft";
    repo = "pict";
    rev = "d529bb1535b725c8f29704f183b23dd344895d02";
    sha256 = "1f3xpcdwihlxd8lj5clzfiz4rybhzdib95nrsnjfl009gh6gbwh0";
  };
  nativeBuildInputs = [ pkgs.cmakeMinimal ];
  nativeCheckInputs = [ pkgs.perl ];
  cmakeFlags = [ "-DPICT_RUN_TESTS_ENABLED=ON" ];
  doCheck = true;
}
