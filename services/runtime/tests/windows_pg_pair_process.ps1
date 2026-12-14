#requires -version 5.1
# The real transition function runs against process handles, NOT SCM.
# Test doubles replace only service bindings, commands and filesystem package checks.
param([string]$Operator=(Join-Path $PSScriptRoot '../packaging/windows/activate-ordivon-runtime-pg-service.ps1'))
$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$tokens=$null;$errors=$null
$ast=[System.Management.Automation.Language.Parser]::ParseFile((Resolve-Path -LiteralPath $Operator).Path,[ref]$tokens,[ref]$errors)
if ($errors.Count) { throw ($errors|Out-String) }
foreach ($name in @('Invoke-FencedPgPair','Assert-Identity','Assert-StoppedDisabled','Assert-PgPairProcess','Get-PgPairRecord')) {
    $fn=$ast.Find({param($n) $n -is [System.Management.Automation.Language.FunctionDefinitionAst] -and $n.Name -eq $name},$true)
    if (-not $fn) { throw "Missing pair function $name" }
    . ([scriptblock]::Create($fn.Extent.Text))
}
function Launch($member) {
    $start=[Diagnostics.ProcessStartInfo]::new()
    if ($env:OS -eq 'Windows_NT') {
        $start.FileName=Join-Path $env:SystemRoot 'System32\cmd.exe'
        $start.Arguments='/d /q /c "set /p done="'
    } else { $start.FileName='/bin/cat' }
    $start.UseShellExecute=$false;$start.RedirectStandardInput=$true
    $start.RedirectStandardOutput=$true;$start.CreateNoWindow=$true
    $member.process=[Diagnostics.Process]::Start($start)
    if ($member.process.HasExited) { throw 'fixture child exited early' }
    $member.pid=$member.process.Id
    $member.ticks=$member.process.StartTime.ToUniversalTime().Ticks
}
function Close-Child($member) {
    $child=$member.process
    if ($null -eq $child) { return }
    $child.StandardInput.Close()
    if (-not $child.WaitForExit(3000)) { throw 'fixture refused to stop' }
    $child.Dispose();$member.process=$null;$member.pid=0
}
function Get-ExactService($Name) {
    $m=$members[$Name]
    if($m.process -and $m.process.HasExited){throw 'external fixture exit'}
    [pscustomobject]@{name=$Name;image=$m.image;mode=$m.mode;account=$m.account;pid=$m.pid;
        state=$(if($m.process){'Running'}else{'Stopped'})}
}
function Assert-LivePgImage($State,$Binary,$Digest,$StartTicks) {
    $m=$members[$State.name]
    if ($m.pid -ne $State.pid -or $m.process.HasExited -or
        ($StartTicks -gt 0 -and $m.process.StartTime.ToUniversalTime().Ticks -ne $StartTicks)) { throw 'generation mismatch' }
}
function Stop-Disabled($Name,$OldPid) {
    $m=$members[$Name]
    if ($OldPid -ne $m.pid) {throw 'unexpected process'}
    if ($Name -eq 'broker' -and $members.runtime.pid) {throw 'broker stopped before runtime'}
    $m.mode='Disabled';Close-Child $m
    $trace.Add("stop:$Name")
    Get-ExactService $Name
}
function Set-PgImageOnly($Image,$Name,$Account) {
    if($members.runtime.pid -or $members.broker.pid -or $members[$Name].account -ne $Account){throw 'unsafe image update'}
    $members[$Name].image=$Image;$trace.Add("bind:$Image")
}
function Start-PgManual($Name) {
    $m=$members[$Name]
    if($Name -eq 'runtime' -and -not $members.broker.pid){throw 'runtime before broker'}
    $m.mode='Manual'
    if($fault -eq "start-$Name"){throw 'injected start failure'}
    Launch $m;$trace.Add("start:$Name")
    if($Name -eq 'runtime' -and $fault -eq 'broker-restarted'){
        Close-Child $members.broker;Launch $members.broker
    }
    if($Name -eq 'runtime' -and $fault -eq 'runtime-lost-ack'){throw 'injected lost acknowledgement'}
}
function Assert-PgPairFiles { if($fault -eq 'bytes' -and $trace.Count -eq 2){throw 'staged bytes changed'} }
function Write-PgPhysicalReceipt($Name,$Value) { $receipts.Add($Name,$Value) }
function Member($name) {
    $m=@{name=$name;pid=0;process=$null;image="old-$name";account="account-$name";mode='Automatic'}
    Launch $m
    $m
}
$members=@{}
try {
    $members.db=Member 'db'
    $dbPid=$members.db.pid
    foreach($fault in @('none','stale','bytes','start-broker','start-runtime','runtime-lost-ack','broker-restarted')) {
        $trace=[Collections.Generic.List[string]]::new();$receipts=@{}
        $pair=@{manifestSha256='fixture';sourceCommit='fixture';candidateManifestDigest='fixture';ownerCommit='fixture'}
        foreach($name in @('broker','runtime')){
            $m=Member $name;$members[$name]=$m
            $pair[$name]=@{name=$name;account=$m.account;old=$m.image;next="new-$name";oldPid=$m.pid;oldTicks=$m.ticks;
                previousBinary="old-$name";binary="new-$name";previousSha256='old';sha256='new';mode=$m.mode}
        }
        $pair.database=@{name='db';pid=$dbPid;ticks=$members.db.ticks}
        if($fault -eq 'stale'){$pair.broker.oldTicks++}
        $reason='';$failed=$false
        try { $null=Invoke-FencedPgPair $pair } catch { $failed=$true; $reason=$_.Exception.Message }
        if ($failed -ne ($fault -ne 'none')) { throw "failure verdict wrong: $fault $reason" }
        if($members.db.pid -ne $dbPid -or $members.db.process.HasExited){throw 'db process changed'}
        if ($fault -eq 'none') {
            if (($trace -join ',') -cne 'stop:runtime,stop:broker,bind:new-runtime,bind:new-broker,start:broker,start:runtime' -or
                $members.runtime.pid -eq $pair.runtime.oldPid -or $members.broker.pid -eq $pair.broker.oldPid -or
                $receipts['scm-observed.json'].fullCutoverAccepted -ne $false) { throw 'incorrect successful transition' }
        } elseif($fault -eq 'stale') {
            if($trace.Count -ne 0 -or $reason -notmatch 'generation'){throw "stale preimage not refused: $reason"}
        } else {
            if ($members.broker.pid -or $members.runtime.pid -or !$receipts.ContainsKey('scm-recovery-required.json')) {throw "partial pair left active: $reason"}
            if($fault -eq 'broker-restarted' -and $receipts.ContainsKey('scm-observed.json')) {throw 'switched broker generation accepted'}
            if ($fault -in @('start-broker','bytes') -and ($members.runtime.image -ne 'old-runtime' -or $members.broker.image -ne 'old-broker')) {throw 'old image bindings not restored'}
            if ($fault -in @('start-runtime','runtime-lost-ack','broker-restarted') -and $members.runtime.image -ne 'new-runtime') {throw 'ambiguous Writer startup rolled back'}
        }
        [ordered]@{case=$fault;trace=@($trace.ToArray());dbStable=$true;scm=$false;pgWriter=$false}|ConvertTo-Json -Compress
        Close-Child $members.runtime; Close-Child $members.broker
    }
} finally {
    foreach ($m in $members.Values){Close-Child $m}
}
