param(
  [Parameter(Mandatory=$true)]
  [ValidateSet('status','install','start','stop','remove')]
  [string]$Command,

  [Parameter(Mandatory=$false)]
  [string]$BrowserHarnessPython,

  [Parameter(Mandatory=$false)]
  [ValidatePattern('^[A-Za-z0-9._ -]+$')]
  [string]$TaskName = 'Ordivon-RealChrome-BrowserHarness',

  [Parameter(Mandatory=$false)]
  [ValidatePattern('^[A-Za-z0-9._-]+$')]
  [string]$DaemonName = 'default',

  [Parameter(Mandatory=$false)]
  [ValidateRange(1,60)]
  [int]$StartTimeoutSeconds = 15
)

$ErrorActionPreference='Stop'
Set-StrictMode -Version Latest
$PowerShellPath='C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'

function Get-InteractiveUser {
  $user=[string](Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).UserName
  if([string]::IsNullOrWhiteSpace($user)){throw 'no interactive Windows user is logged on'}
  return $user.Trim()
}

function Get-BrowserProcess {
  $rows=@(Get-CimInstance Win32_Process -Filter "name='chrome.exe'" -ErrorAction SilentlyContinue)
  foreach($row in $rows){
    $cmd=[string]$row.CommandLine
    if($cmd -notmatch ' --type='){return $row}
  }
  return $null
}

function Get-TaskState([string]$Name) {
  $task=Get-ScheduledTask -TaskName $Name -ErrorAction SilentlyContinue
  if($null -eq $task){return $null}
  return [string]$task.State
}

function Test-BrowserHarnessPython {
  if([string]::IsNullOrWhiteSpace($BrowserHarnessPython)){return $false}
  return (Test-Path -LiteralPath $BrowserHarnessPython -PathType Leaf)
}


function Get-BrowserHarnessExe {
  if(-not (Test-BrowserHarnessPython)){return $null}
  $candidate=Join-Path (Split-Path -Parent $BrowserHarnessPython) 'browser-harness.exe'
  if(Test-Path -LiteralPath $candidate -PathType Leaf){return $candidate}
  return $null
}

function Stop-DaemonClean {
  $exe=Get-BrowserHarnessExe
  if($null -eq $exe){return $false}
  $oldName=$env:BU_NAME
  try {
    $env:BU_NAME=$DaemonName
    & $exe --reload *> $null
    return ($LASTEXITCODE -eq 0)
  }
  finally {
    if($null -eq $oldName){Remove-Item Env:BU_NAME -ErrorAction SilentlyContinue}else{$env:BU_NAME=$oldName}
  }
}

function Get-DaemonState {
  if(-not (Test-BrowserHarnessPython)){
    return [ordered]@{daemonAlive=$false;daemonReady=$false;approvalWaiting=$false;parkedDaemon=$false;probeStanding='BROWSER_HARNESS_PYTHON_UNAVAILABLE'}
  }
  $oldName=$env:BU_NAME
  try {
    $env:BU_NAME=$DaemonName
    $code=@'
import json
import browser_harness.admin as a

tail = a._log_tail(None) or ""
parked = a._parked_daemon_pid() is not None
starting = a._starting_daemon_pid() is not None
print(json.dumps({
    "daemonAlive": bool(a.daemon_alive()),
    "daemonReady": bool(a.daemon_browser_ready()),
    "approvalWaiting": tail.startswith("handshake-wait") and (parked or starting),
    "parkedDaemon": parked,
    "startingDaemon": starting,
    "probeStanding": "OBSERVED",
}, sort_keys=True))
'@
    $raw=@($code | & $BrowserHarnessPython - 2>$null)
    if($LASTEXITCODE -ne 0 -or $raw.Count -eq 0){
      return [ordered]@{daemonAlive=$false;daemonReady=$false;approvalWaiting=$false;parkedDaemon=$false;probeStanding='DAEMON_PROBE_FAILED'}
    }
    return ($raw[-1] | ConvertFrom-Json -ErrorAction Stop)
  }
  catch {
    return [ordered]@{daemonAlive=$false;daemonReady=$false;approvalWaiting=$false;parkedDaemon=$false;probeStanding='DAEMON_PROBE_FAILED'}
  }
  finally {
    if($null -eq $oldName){Remove-Item Env:BU_NAME -ErrorAction SilentlyContinue}else{$env:BU_NAME=$oldName}
  }
}

function New-DaemonActionArguments {
  if(-not (Test-BrowserHarnessPython)){throw 'BrowserHarnessPython is unavailable'}
  $escapedPython=$BrowserHarnessPython.Replace("'","''")
  $escapedName=$DaemonName.Replace("'","''")
  $script=@"
`$ErrorActionPreference='Stop'
`$env:BU_NAME='$escapedName'
`$env:BH_OPEN_LIVE_URL='0'
`$env:BH_TAB_MARKER='0'
Remove-Item Env:BU_CDP_WS -ErrorAction SilentlyContinue
Remove-Item Env:BU_CDP_URL -ErrorAction SilentlyContinue
& '$escapedPython' -m browser_harness.daemon
exit `$LASTEXITCODE
"@
  $encoded=[Convert]::ToBase64String([Text.Encoding]::Unicode.GetBytes($script))
  return '-NoProfile -NonInteractive -WindowStyle Hidden -EncodedCommand '+$encoded
}

function Emit([string]$Standing,[bool]$MutationAttempted,[hashtable]$Extra) {
  $payload=[ordered]@{
    schemaVersion=1
    kind='ordivon.agent-automation.real-chrome-browser-harness-carrier'
    command=$Command
    standing=$Standing
    taskName=$TaskName
    daemonName=$DaemonName
    mutationAttempted=$MutationAttempted
    browserControlAuthorityGranted=$false
    providerEffectAuthorized=$false
  }
  foreach($k in $Extra.Keys){$payload[$k]=$Extra[$k]}
  $payload | ConvertTo-Json -Compress -Depth 6
}

switch($Command){
  'status' {
    $state=Get-DaemonState
    $taskState=Get-TaskState $TaskName
    $standing=if($state.daemonReady){'READY'}elseif($state.approvalWaiting -or $state.parkedDaemon){'HUMAN_APPROVAL_REQUIRED'}elseif($null -eq $taskState){'TASK_ABSENT'}elseif($taskState -eq 'Running'){'STARTING'}else{'STOPPED'}
    Emit $standing $false @{
      interactiveUser=Get-InteractiveUser
      taskState=$taskState
      chromeRunning=($null -ne (Get-BrowserProcess))
      browserHarnessPythonPresent=(Test-BrowserHarnessPython)
      daemonAlive=[bool]$state.daemonAlive
      daemonReady=[bool]$state.daemonReady
      approvalWaiting=[bool]$state.approvalWaiting
      parkedDaemon=[bool]$state.parkedDaemon
      probeStanding=[string]$state.probeStanding
    }
    exit 0
  }

  'install' {
    if(-not (Test-BrowserHarnessPython)){throw 'BrowserHarnessPython is unavailable'}
    $user=Get-InteractiveUser
    $old=Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    $existingState=Get-DaemonState
    if($null -ne $old -and [string]$old.State -eq 'Running'){throw 'refusing to replace a running browser-harness carrier task'}
    if($existingState.daemonAlive){throw 'refusing to replace while browser-harness daemon is alive; stop first'}
    if($null -ne $old){Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop}
    $action=New-ScheduledTaskAction -Execute $PowerShellPath -Argument (New-DaemonActionArguments)
    $principal=New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
    $settings=New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero)
    Register-ScheduledTask -TaskName $TaskName -Action $action -Principal $principal -Settings $settings -Force | Out-Null
    Emit 'INSTALLED' $true @{
      interactiveUser=$user
      taskState=Get-TaskState $TaskName
      browserHarnessPythonPresent=$true
      passwordStored=$false
    }
    exit 0
  }

  'start' {
    if($null -eq (Get-BrowserProcess)){throw 'Chrome is not running; start the real-Chrome user-session carrier first'}
    if(-not (Test-BrowserHarnessPython)){throw 'BrowserHarnessPython is unavailable'}
    $task=Get-ScheduledTask -TaskName $TaskName -ErrorAction Stop
    if([string]$task.State -ne 'Running'){Start-ScheduledTask -TaskName $TaskName -ErrorAction Stop}
    $deadline=(Get-Date).AddSeconds($StartTimeoutSeconds)
    do {
      Start-Sleep -Milliseconds 250
      $state=Get-DaemonState
      if($state.daemonReady){
        Emit 'READY' $true @{taskState=Get-TaskState $TaskName;daemonAlive=[bool]$state.daemonAlive;daemonReady=$true;approvalWaiting=$false}
        exit 0
      }
      if($state.approvalWaiting -or $state.parkedDaemon){
        Emit 'HUMAN_APPROVAL_REQUIRED' $true @{taskState=Get-TaskState $TaskName;daemonAlive=[bool]$state.daemonAlive;daemonReady=$false;approvalWaiting=$true;instruction='Approve that exact Chrome popup; no replacement connection was started.'}
        exit 2
      }
      $taskState=Get-TaskState $TaskName
      if($taskState -ne 'Running'){
        Emit 'START_FAILED' $true @{taskState=$taskState;daemonAlive=[bool]$state.daemonAlive;daemonReady=$false;approvalWaiting=$false;probeStanding=[string]$state.probeStanding}
        exit 3
      }
    } while((Get-Date)-lt $deadline)
    Emit 'START_TIMEOUT' $true @{taskState=Get-TaskState $TaskName;daemonAlive=[bool]$state.daemonAlive;daemonReady=[bool]$state.daemonReady;approvalWaiting=[bool]$state.approvalWaiting}
    exit 4
  }

  'stop' {
    $task=Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if($null -eq $task){Emit 'TASK_ABSENT' $false @{daemonAlive=[bool](Get-DaemonState).daemonAlive};exit 0}
    $cleanRequested=Stop-DaemonClean
    if([string]$task.State -eq 'Running'){Stop-ScheduledTask -TaskName $TaskName -ErrorAction Stop}
    $deadline=(Get-Date).AddSeconds(10)
    do{Start-Sleep -Milliseconds 250;$state=Get-DaemonState}while($state.daemonAlive -and (Get-Date)-lt $deadline)
    $remaining=[bool]$state.daemonAlive
    Emit $(if($remaining){'STOP_INCOMPLETE'}else{'STOPPED'}) $true @{taskState=Get-TaskState $TaskName;daemonAlive=$remaining;daemonReady=[bool]$state.daemonReady;cleanShutdownRequested=[bool]$cleanRequested}
    if($remaining){exit 4}
    exit 0
  }

  'remove' {
    $task=Get-ScheduledTask -TaskName $TaskName -ErrorAction SilentlyContinue
    if($null -eq $task){Emit 'TASK_ABSENT' $false @{};exit 0}
    if([string]$task.State -eq 'Running'){throw 'refusing to remove a running browser-harness carrier task'}
    if((Get-DaemonState).daemonAlive){throw 'refusing to remove while browser-harness daemon is alive; stop first'}
    Unregister-ScheduledTask -TaskName $TaskName -Confirm:$false -ErrorAction Stop
    Emit 'REMOVED' $true @{}
    exit 0
  }
}
