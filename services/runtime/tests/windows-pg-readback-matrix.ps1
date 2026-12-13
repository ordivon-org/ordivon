param([Parameter(Mandatory=$true)][string]$EntryPath)
$ErrorActionPreference='Stop'
$entry=(Resolve-Path -LiteralPath $EntryPath).ProviderPath
$token=[IO.Path]::GetTempFileName()
$pkg=$token+'.staged'
$pgImage=Join-Path $pkg 'ordivon-runtime-pg.exe'
$brokerImage=Join-Path $pkg 'ordivon-windows-privileged-broker.exe'
$launcher=Join-Path $pkg 'ordivon-windows-pg-job-launcher.exe'
try {
 [IO.File]::WriteAllText($token,'synthetic-not-a-credential')
 # Complete package fixture: real bytes and file checks, synthetic SCM and HTTP.
 $names=@('ordivon-runtime-pg.exe','ordivon-windows-pg-job-launcher.exe','ordivon-windows-privileged-broker.exe',
  'packaging/windows/materialize-ordivon-runtime-service.ps1','packaging/windows/activate-ordivon-runtime-pg-service.ps1',
  'packaging/windows/windows-pg-release-provenance.ps1','scripts/windows-native-runtime-pg-acceptance.ps1')
 $files=@(foreach($name in $names){
  $file=Join-Path $pkg $name
  [void][IO.Directory]::CreateDirectory([IO.Path]::GetDirectoryName($file))
  [IO.File]::WriteAllText($file,$name)
  @{path=$name;size=(Get-Item $file).Length;sha256=(Get-FileHash $file).Hash.ToLowerInvariant()}
 })
 $manifest=@{schemaVersion=1;kind='ordivon.windows-pg-release';truthRole='builder-manifest-claim-bound-to-exact-bytes-not-reproducible-build-proof'
  source=@{commit='a'*40;runtimeTree='b'*40;runtimeSourceArchiveSha256='c'*64;cargoLockSha256='d'*64};files=$files}
 $mf=Join-Path $pkg 'manifest.json'
 [IO.File]::WriteAllText($mf,($manifest|ConvertTo-Json -Depth 8),[Text.UTF8Encoding]::new($false))
 $fixturePair=@{PackageRoot=$pkg;SourceCommit=$manifest.source.commit;ManifestSha256=(Get-FileHash $mf).Hash;
  RuntimeSha256=$files[0].sha256;LauncherSha256=$files[1].sha256;BrokerService='FixtureBroker';DatabaseService='FixtureDb';
  RuntimeImage=('"'+$pgImage+'" --windows-service --env-file "fixture.env"');
  BrokerImage=('"'+$brokerImage+'" --service --service-name FixtureBroker --pipe-name fixture --launcher-path "'+$launcher+'" --launcher-sha256 '+$files[1].sha256+' --allowed-client-sid S-1-5-80-1 --allowed-bundle-root "fixture"')}
 $jb='job-synthetic';$at='attempt-synthetic';$req='req-proof';$marker='proof-opaque-marker'
 $artifactBody='{"sessionId":1,"marker":"proof-opaque-marker"}'
 $b=[Text.Encoding]::UTF8.GetBytes($artifactBody);$h=[Security.Cryptography.SHA256]::Create();try{$dig='sha256:'+([BitConverter]::ToString($h.ComputeHash($b))).Replace('-','').ToLowerInvariant()}finally{$h.Dispose()}
 function Invoke-WebRequest {
  param([switch]$UseBasicParsing,$Method,$Uri,$Headers,$ContentType,$Body,$TimeoutSec,$MaximumRedirection)
  $x=$Body|ConvertFrom-Json;$n=$x.params.name;$global:observed+=$n
  if ($MaximumRedirection -ne 0 -or [string]$Uri -cne 'http://127.0.0.1:19222/mcp' -or $Method -cne 'Post' -or $x.method -cne 'tools/call' -or $Headers.Authorization -cne 'Bearer synthetic-not-a-credential') {throw 'WRONG TRANSPORT'}
  switch -exact ($n){
   'runtime.describe'{
    $ld=if($global:arm -eq 'pair-old-provider'){'e'*64}else{$fixturePair.LauncherSha256}
    $v=@{node=@{nodeId=$global:nodeResponse;platform='windows';native=$true}
     targets=@(@{target='windows_native';available=$true;executionProvider=@{contract='windows_native_launcher_v1';executableDigest="sha256:$ld"}})}
   }
   'job.get'{if ($x.params.arguments.jobId -cne $jb){throw 'wrong job'};$v=@{schemaVersion=2;migrationVersion=0;job=@{createdAtMs=$(if($global:arm -eq 'pair-old-job'){1}else{1796200000000});jobId=$jb;clientRequestId=$req;resolution='succeeded';mechanicallyConverged=$true};attemptsTruncated=$false;eventsTruncated=$false;attempts=@(@{attemptId=$at;state='succeeded';exitCode=0;resultAvailable=$true;reservationState='released'});artifacts=@{truncated=0};timeline=@(@{eventType='DISPATCH_ISSUED';attemptId=$at})}}
   'artifact.read'{if ($x.params.arguments.jobId -cne $jb -or $x.params.arguments.artifactId -cne "$at.stdout"){throw 'wrong artifact'};$v=@{jobId=$jb;artifactId="$at.stdout";eof=$true;offset=0;nextOffset=$b.Length;content=$artifactBody;digest=$dig}}
   default{throw "ILLEGAL EFFECT $n"}
  }
  return @{Headers=@{'Content-Type'='application/json'};Content=(@{id=$x.id;result=@{structuredContent=$v}}|ConvertTo-Json -Depth 15 -Compress)}
 }

 # Rows stand for (mode, registered service, process generation, listener, receipt).
 # Mock every join and HTTP: this suite does not contact SCM or a real endpoint.
 function Get-CimInstance {
  param($ClassName,$Filter,$ErrorAction)
  $broker=$Filter -in @("Name='FixtureBroker'",'ProcessId=333')
  $image=if($broker){$brokerImage}else{$pgImage}
  $command=if($broker){$fixturePair.BrokerImage}else{$fixturePair.RuntimeImage}
  if($broker -and $global:arm -eq 'pair-old-command'){$command=$command.Replace($launcher,'other-launcher.exe')}
  if($ClassName -ceq 'Win32_Service'){
    $global:authorityChecks++
    if($global:arm -eq 'wrong-image'){$command='"'+(Join-Path $pkg 'gateway.exe')+'"'}
    if($broker){
     return [pscustomobject]@{Name='FixtureBroker';ProcessId=333;State='Running';PathName=$command
      StartName=$(if($global:arm -eq 'pair-account'){'other'}else{'LocalSystem'})
      StartMode=$(if($global:arm -eq 'pair-manual'){'Manual'}else{'Auto'});DelayedAutoStart=$false}
    }
    return [pscustomobject]@{Name=$sn;ProcessId=222;State='Running';PathName=$command;StartName="NT SERVICE\$sn";StartMode='Auto';DelayedAutoStart=$false}
  }
  if($ClassName -cne 'Win32_Process'){throw 'unexpected native authority query'}
  $date=[datetime]::new(2026,12,1)
  if(($global:arm -eq 'mid-read-drift' -and $global:observed.Count -ge 1) -or
     ($global:arm -eq 'last-read-drift' -and $global:observed.Count -ge 3)){$date=$date.AddSeconds(3)}
  if($broker -and $global:arm -eq 'pair-restarted' -and $global:observed.Count -gt 0){$date=$date.AddSeconds(3)}
  if($broker -and $global:arm -eq 'pair-old-image'){$image=Join-Path $pkg 'old.exe'}
  return [pscustomobject]@{ExecutablePath=$image;CreationDate=$date;CommandLine=$command}
 }
 function Get-Service {
  param($Name,$ErrorAction)
  $db=if($global:arm -eq 'pair-wrong-db'){'other'}else{'FixtureDb'}
  [pscustomobject]@{RequiredServices=@([pscustomobject]@{Name='FixtureBroker'},[pscustomobject]@{Name=$db})}
 }
 function Get-NetTCPConnection {
  param($State,$LocalAddress,$LocalPort,$ErrorAction)
  if($LocalAddress -cne '127.0.0.1' -or $State -cne 'Listen' -or $LocalPort -ne 19222){throw 'unexpected listener query'}
  if($global:arm -eq 'no-listener'){return}
  $listener=[pscustomobject]@{OwningProcess=222}
  if($global:arm -eq 'wrong-owner'){$listener.OwningProcess=333}
  if($global:arm -eq 'duplicate-listener'){$listener}
  return $listener
 }
 $rows=@(
  @('pair-ok','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','OK',3),
  @('pair-stale-launcher','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair launcher*',0),
  @('pair-stale-pin','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair launcher*',0),
  @('pair-old-package','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*manifest digest changed*',0),
  @('pair-tampered-broker','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*Package member commitment*',0),
  @('pair-old-image','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair image*',0),
  @('pair-old-command','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair image*',0),
  @('pair-manual','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair service*',0),
  @('pair-account','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair service*',0),
  @('pair-wrong-db','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair dependency*',0),
  @('pair-old-provider','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair provider*',1),
  @('pair-old-job','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair generation*',2),
  @('pair-restarted','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*pair changed*',3),
  @('production-read','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','OK',3),
  @('candidate-read','PgSession1Readback','OrdivonSyntheticCandidate','synthetic-pg','OK',3),
  @('legacy-port','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*unbound production PG*',0),
  @('wrong-owner','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*exact MCP listener*',0),
  @('no-listener','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*exact MCP listener*',0),
  @('duplicate-listener','PgSession1Readback','OrdivonSyntheticCandidate','synthetic-pg','*exact MCP listener*',0),
  @('wrong-image','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*SCM image*',0),
  @('mid-read-drift','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*instance changed*',1),
  @('last-read-drift','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*instance changed*',3),
  @('wrong-pg-node','PgSession1Readback','OrdivonRuntimePg','windows-other','*unbound production PG*',0),
  @('legacy','PgSession1Readback','OrdivonRuntime','windows-main','*production service name*',0),
  @('write-prepare','PrepareFixture','OrdivonRuntimePg','windows-main-pg','*production node identity*',0),
  @('write-admit','WorkspaceCwdAdmission','OrdivonRuntimePg','windows-main-pg','*production node identity*',0),
  @('bad-marker','PgSession1Readback','OrdivonRuntimePg','windows-main-pg','*PHYSICAL_PROBE_MISMATCH*',3)
 )
 $basePair=@{}+$fixturePair
 foreach ($row in $rows){
  $global:arm=$row[0];
  $fixturePair=@{}+$basePair
  if($global:arm -eq 'pair-stale-launcher'){$fixturePair.BrokerImage=$fixturePair.BrokerImage.Replace($launcher,'old.exe')}
  if($global:arm -eq 'pair-stale-pin'){$fixturePair.BrokerImage=$fixturePair.BrokerImage.Replace($fixturePair.LauncherSha256,('0'*64))}
  if($global:arm -eq 'pair-old-package'){$fixturePair.ManifestSha256='0'*64}
  [IO.File]::WriteAllText($brokerImage,$names[2])
  if($global:arm -eq 'pair-tampered-broker'){[IO.File]::AppendAllText($brokerImage,'stale')}
  $global:observed=@();$global:authorityChecks=0
  $sn=$row[2];$global:nodeResponse=$row[3];$m=if($global:arm -eq 'bad-marker'){'different'}else{$marker}
  # Missing token on an ownership mismatch: the specific SCM refusal must come first.
  $tf=if($global:arm -eq 'wrong-owner'){$token+'.absent'}else{$token}
  $ep=if($global:arm -eq 'legacy-port'){'http://127.0.0.1:8897/mcp'}else{'http://127.0.0.1:19222/mcp'}
  try{
   $extra=@{}
   if($global:arm -like 'pair-*'){$extra.ExpectedServicePair=$fixturePair}
   $result=& $entry @extra -Mode $row[1] -ServiceName $sn -Endpoint $ep -ExpectedNodeId $row[3] -TokenFile $tf -JobId $jb -ExpectedAttemptId $at -ExpectedClientRequestId $req -ExpectedMarker $m
   $doc=$result|ConvertFrom-Json
   if($doc.pgProjectionQualified -ne $true -or $doc.session1ArtifactQualified -ne $true -or $doc.cutoverAccepted -ne $false){throw 'wrong scope'}
   if($global:arm -like 'pair-*' -and ($doc.servicePair.broker.pid -ne 333 -or $doc.servicePair.runtime.pid -ne 222 -or
      $doc.servicePair.manifestSha256 -ine $fixturePair.ManifestSha256 -or $doc.uniqueWriterQualified -ne $false)){throw 'wrong pair receipt'}
   $got='OK'
  }catch{$got=$_.Exception.Message}
  $count=[int]$row[5];$sequence= @('runtime.describe','job.get','artifact.read') | Select-Object -First $count
  if($got -notlike $row[4] -or $global:observed.Count -ne $count -or ($global:observed -join '|') -cne ($sequence -join '|')){throw ("wrong result: "+$global:arm+" got="+$got+" calls="+($global:observed -join ','))}
  Write-Output ("PASS "+$global:arm+" calls="+$count)
 }
}finally{[IO.File]::Delete($token);if([IO.Directory]::Exists($pkg)){[IO.Directory]::Delete($pkg,$true)}}
