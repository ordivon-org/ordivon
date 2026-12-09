param([Parameter(Mandatory=$true)][string]$EntryPath)
$ErrorActionPreference='Stop'
$source=[IO.File]::ReadAllText((Resolve-Path -LiteralPath $EntryPath).ProviderPath,[Text.Encoding]::UTF8)
$entry=[ScriptBlock]::Create($source)
$token=[IO.Path]::GetTempFileName()
try {
 [IO.File]::WriteAllText($token,'synthetic-not-a-credential')
 $jb='job-synthetic';$at='attempt-synthetic';$req='req-proof';$marker='proof-opaque-marker'
 $artifactBody='{"sessionId":1,"marker":"proof-opaque-marker"}'
 $b=[Text.Encoding]::UTF8.GetBytes($artifactBody);$h=[Security.Cryptography.SHA256]::Create();try{$dig='sha256:'+([BitConverter]::ToString($h.ComputeHash($b))).Replace('-','').ToLowerInvariant()}finally{$h.Dispose()}
 function Invoke-WebRequest {
  param([switch]$UseBasicParsing,$Method,$Uri,$Headers,$ContentType,$Body,$TimeoutSec,$MaximumRedirection)
  $x=$Body|ConvertFrom-Json;$n=$x.params.name;$global:observed+=$n
  if ($MaximumRedirection -ne 0 -or [string]$Uri -cne 'http://127.0.0.1:19222/mcp' -or $Method -cne 'Post' -or $x.method -cne 'tools/call' -or $Headers.Authorization -cne 'Bearer synthetic-not-a-credential') {throw 'WRONG TRANSPORT'}
  switch -exact ($n){
   'runtime.describe'{$v=@{node=@{nodeId=$global:nodeResponse;platform='windows';native=$true}}}
   'job.get'{if ($x.params.arguments.jobId -cne $jb){throw 'wrong job'};$v=@{schemaVersion=2;migrationVersion=0;job=@{jobId=$jb;clientRequestId=$req;resolution='succeeded';mechanicallyConverged=$true};attemptsTruncated=$false;eventsTruncated=$false;attempts=@(@{attemptId=$at;state='succeeded';exitCode=0;resultAvailable=$true;reservationState='released'});artifacts=@{truncated=0};timeline=@(@{eventType='DISPATCH_ISSUED';attemptId=$at})}}
   'artifact.read'{if ($x.params.arguments.jobId -cne $jb -or $x.params.arguments.artifactId -cne "$at.stdout"){throw 'wrong artifact'};$v=@{jobId=$jb;artifactId="$at.stdout";eof=$true;offset=0;nextOffset=$b.Length;content=$artifactBody;digest=$dig}}
   default{throw "ILLEGAL EFFECT $n"}
  }
  return @{Headers=@{'Content-Type'='application/json'};Content=(@{id=$x.id;result=@{structuredContent=$v}}|ConvertTo-Json -Depth 15 -Compress)}
 }

 # Rows stand for (mode, registered service, process generation, listener, receipt).
 # Mock every join and HTTP: this suite does not contact SCM or a real endpoint.
 function Get-CimInstance {
  param($ClassName,$Filter,$ErrorAction)
  $image='C:\Synthetic\ordivon-runtime-pg.exe'
  if($ClassName -ceq 'Win32_Service'){
    $global:authorityChecks++
    if($global:arm -eq 'wrong-image'){$image='C:\Synthetic\gateway.exe'}
    return [pscustomobject]@{Name=$sn;ProcessId=222;State='Running';PathName=('"'+$image+'" --synthetic')}
  }
  if($ClassName -cne 'Win32_Process'){throw 'unexpected native authority query'}
  $date=[datetime]::new(2026,12,1)
  if(($global:arm -eq 'mid-read-drift' -and $global:observed.Count -ge 1) -or
     ($global:arm -eq 'last-read-drift' -and $global:observed.Count -ge 3)){$date=$date.AddSeconds(3)}
  return [pscustomobject]@{ExecutablePath=$image;CreationDate=$date}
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
 foreach ($row in $rows){
  $global:arm=$row[0];$global:observed=@();$global:authorityChecks=0
  $sn=$row[2];$global:nodeResponse=$row[3];$m=if($global:arm -eq 'bad-marker'){'different'}else{$marker}
  # Missing token on an ownership mismatch: the specific SCM refusal must come first.
  $tf=if($global:arm -eq 'wrong-owner'){$token+'.absent'}else{$token}
  $ep=if($global:arm -eq 'legacy-port'){'http://127.0.0.1:8897/mcp'}else{'http://127.0.0.1:19222/mcp'}
  try{
   $result=& $entry -Mode $row[1] -ServiceName $sn -Endpoint $ep -ExpectedNodeId $row[3] -TokenFile $tf -JobId $jb -ExpectedAttemptId $at -ExpectedClientRequestId $req -ExpectedMarker $m
   $doc=$result|ConvertFrom-Json
   if($doc.pgProjectionQualified -ne $true -or $doc.session1ArtifactQualified -ne $true -or $doc.cutoverAccepted -ne $false){throw 'wrong scope'}
   $got='OK'
  }catch{$got=$_.Exception.Message}
  $count=[int]$row[5];$sequence= @('runtime.describe','job.get','artifact.read') | Select-Object -First $count
  if($got -notlike $row[4] -or $global:observed.Count -ne $count -or ($global:observed -join '|') -cne ($sequence -join '|')){throw ("wrong result: "+$global:arm+" got="+$got+" calls="+($global:observed -join ','))}
  Write-Output ("PASS "+$global:arm+" calls="+$count)
 }
}finally{[IO.File]::Delete($token)}
