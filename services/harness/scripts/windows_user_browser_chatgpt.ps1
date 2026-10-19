[CmdletBinding()]
param(
    [Parameter(Mandatory=$true)][ValidateSet('classify','materialize','reconcile','observe','release','session-export')][string]$Mode,
    [string]$EffectId,
    [string]$RequestDigest,
    [string]$PromptPath,
    [string]$PromptDigest,
    [string]$AttachmentManifestPath,
    [string]$AttachmentManifestDigest,
    [string]$StageRoot,
    [string]$SessionBundlePath,
    [string]$TargetResource,
    [Parameter(Mandatory=$true)][string]$ProxyUrl,
    [ValidateSet('refuse','new-window')][string]$ExistingBrowserPolicy='new-window',
    [string]$ChromePath='C:\Program Files\Google\Chrome\Application\chrome.exe'
)

$ErrorActionPreference='Stop'

function Test-WholeChromeArg([string]$CommandLine,[string]$Flag) {
    if([string]::IsNullOrWhiteSpace($CommandLine)){return $false}
    $boundary='(?<!\S)'+[regex]::Escape($Flag)+'(?!\S)'
    return [regex]::IsMatch($CommandLine,$boundary)
}

function Test-ExistingChromeNetworkFence([string]$ExpectedProxy) {
    # A new window can reuse an existing Chrome root process and ignore our
    # fresh launch flags; inspect live process arguments before any provider effect.
    try {
        $roots=@(Get-CimInstance Win32_Process -Filter "Name='chrome.exe'" -ErrorAction Stop |
            Where-Object { ([string]$_.CommandLine) -notmatch '(?<!\S)--type=' })
    } catch { return $false }
    if($roots.Count -eq 0){return $false}
    $flags=@(
        ('--proxy-server='+$ExpectedProxy),
        '--disable-quic',
        '--proxy-bypass-list=<-loopback>',
        '--force-webrtc-ip-handling-policy=disable_non_proxied_udp'
    )
    foreach($root in $roots){
        $line=[string]$root.CommandLine
        foreach($flag in $flags){
            if(-not (Test-WholeChromeArg $line $flag)){return $false}
        }
    }
    return $true
}

Add-Type -AssemblyName UIAutomationClient
Add-Type -AssemblyName UIAutomationTypes

$PersistentBrowserHarnessTaskName='Ordivon-RealChrome-BrowserHarness'
$PersistentBrowserHarnessCarrierPath='C:\\ProgramData\\Ordivon\\chat-ingress\\windows_real_chrome_browser_harness_carrier.ps1'
$PersistentBrowserHarnessExpectedVersion='0.1.13'
$PersistentBrowserHarnessPowerShell='C:\\Windows\\System32\\WindowsPowerShell\\v1.0\\powershell.exe'

function Get-PersistentBrowserHarnessBinding([bool]$RequireRunning=$true) {
    try {
        $task=Get-ScheduledTask -TaskName $PersistentBrowserHarnessTaskName -ErrorAction Stop
    } catch {
        return $null
    }
    $taskState=[string]$task.State
    if($RequireRunning -and $taskState -ne 'Running'){return $null}
    if([string]$task.Principal.LogonType -ne 'Interactive'){return $null}
    if([string]$task.Principal.RunLevel -ne 'Limited'){return $null}
    try {
        $interactiveUser=[string](Get-CimInstance Win32_ComputerSystem -ErrorAction Stop).UserName
    } catch {
        return $null
    }
    if([string]::IsNullOrWhiteSpace($interactiveUser)){return $null}
    try {
        $principalSid=([System.Security.Principal.NTAccount]::new(
            [string]$task.Principal.UserId
        )).Translate([System.Security.Principal.SecurityIdentifier]).Value
        $interactiveSid=([System.Security.Principal.NTAccount]::new(
            $interactiveUser
        )).Translate([System.Security.Principal.SecurityIdentifier]).Value
    } catch {
        return $null
    }
    if(
        [string]::IsNullOrWhiteSpace([string]$principalSid) -or
        [string]::IsNullOrWhiteSpace([string]$interactiveSid) -or
        [string]$principalSid -ne [string]$interactiveSid
    ){return $null}
    $actions=@($task.Actions)
    if($actions.Count -ne 1){return $null}
    $action=$actions[0]
    if([string]$action.Execute -ne 'C:\Windows\System32\WindowsPowerShell\v1.0\powershell.exe'){return $null}
    $arguments=[string]$action.Arguments
    $encoded=[regex]::Match($arguments,'-EncodedCommand\s+([A-Za-z0-9+/=]+)')
    if(-not $encoded.Success){return $null}
    try {
        $decoded=[Text.Encoding]::Unicode.GetString([Convert]::FromBase64String($encoded.Groups[1].Value))
    } catch {
        return $null
    }
    $daemonName=$null
    $pythonPath=$null
    foreach($rawLine in @($decoded -split '[\r\n]+')){
        $line=([string]$rawLine).Trim()
        if($null -eq $daemonName -and $line -match '^\$env:BU_NAME=''([A-Za-z0-9._-]+)''$'){
            $daemonName=[string]$Matches[1]
            continue
        }
        if($null -eq $pythonPath -and $line -match '^& ''([^'']+\\Scripts\\python\.exe)'' -m browser_harness\.daemon$'){
            $pythonPath=[string]$Matches[1]
        }
    }
    if([string]::IsNullOrWhiteSpace($daemonName) -or [string]::IsNullOrWhiteSpace($pythonPath)){return $null}
    if(-not (Test-Path -LiteralPath $pythonPath -PathType Leaf)){return $null}
    $browserHarnessExe=Join-Path (Split-Path -Parent $pythonPath) 'browser-harness.exe'
    if(-not (Test-Path -LiteralPath $browserHarnessExe -PathType Leaf)){return $null}
    return [pscustomobject]@{
        TaskName=$PersistentBrowserHarnessTaskName
        DaemonName=$daemonName
        PythonPath=$pythonPath
        BrowserHarnessExe=$browserHarnessExe
        TaskState=$taskState
        InteractiveUser=$interactiveUser
    }
}

function Invoke-WithPersistentBrowserHarnessEnvironment($Binding,[scriptblock]$Action) {
    $names=@('BU_NAME','BH_REQUIRE_EXISTING_DAEMON','BH_OPEN_LIVE_URL','BH_TAB_MARKER')
    $previous=@{}
    foreach($name in $names){
        $previous[$name]=[Environment]::GetEnvironmentVariable($name,'Process')
    }
    try {
        [Environment]::SetEnvironmentVariable('BU_NAME',[string]$Binding.DaemonName,'Process')
        [Environment]::SetEnvironmentVariable('BH_REQUIRE_EXISTING_DAEMON','1','Process')
        [Environment]::SetEnvironmentVariable('BH_OPEN_LIVE_URL','0','Process')
        [Environment]::SetEnvironmentVariable('BH_TAB_MARKER','0','Process')
        return & $Action
    } finally {
        foreach($name in $names){
            [Environment]::SetEnvironmentVariable($name,$previous[$name],'Process')
        }
    }
}

function Test-PersistentBrowserHarnessReady {
    $binding=Get-PersistentBrowserHarnessBinding
    if($null -eq $binding){return $false}
    try {
        $raw=Invoke-WithPersistentBrowserHarnessEnvironment $binding {
            @(& $binding.BrowserHarnessExe doctor --json --require-existing-daemon 2>$null)
        }
        if($LASTEXITCODE -ne 0 -or @($raw).Count -eq 0){return $false}
        $value=(@($raw)[-1] | ConvertFrom-Json -ErrorAction Stop)
        return (
            $value.healthy -eq $true -and
            [string]$value.version -eq $PersistentBrowserHarnessExpectedVersion -and
            $null -ne $value.daemon -and
            $value.daemon.alive -eq $true -and
            $value.daemon.browser_ready -eq $true
        )
    } catch {
        return $false
    }
}


function Invoke-PersistentBrowserHarnessCarrier($Binding,[string]$Command) {
    if($Command -notin @('status','start')){throw 'unsupported persistent Browser Harness carrier command'}
    if($null -eq $Binding){throw 'persistent Browser Harness task binding unavailable'}
    if(-not (Test-Path -LiteralPath $PersistentBrowserHarnessCarrierPath -PathType Leaf)){
        throw 'persistent Browser Harness carrier script unavailable'
    }
    $args=@(
        '-NoProfile','-NonInteractive','-ExecutionPolicy','Bypass',
        '-File',$PersistentBrowserHarnessCarrierPath,
        '-Command',$Command,
        '-BrowserHarnessPython',[string]$Binding.PythonPath,
        '-TaskName',[string]$Binding.TaskName,
        '-DaemonName',[string]$Binding.DaemonName,
        '-StartTimeoutSeconds','15'
    )
    $raw=@(& $PersistentBrowserHarnessPowerShell @args 2>$null)
    $exitCode=$LASTEXITCODE
    if(@($raw).Count -eq 0){throw 'persistent Browser Harness carrier returned no receipt'}
    $receipt=(@($raw)[-1] | ConvertFrom-Json -ErrorAction Stop)
    if([string]$receipt.kind -ne 'ordivon.agent-automation.real-chrome-browser-harness-carrier'){
        throw 'persistent Browser Harness carrier receipt kind mismatch'
    }
    return [pscustomobject]@{ExitCode=[int]$exitCode;Receipt=$receipt}
}

function Ensure-FirstPartyTurnObserverReadyBeforeSend {
    if(Test-PersistentBrowserHarnessReady){
        return [pscustomobject]@{Standing='READY';Detail='existing approved persistent Browser Harness client is ready';MutationAttempted=$false}
    }
    $binding=Get-PersistentBrowserHarnessBinding $false
    if($null -eq $binding){
        return [pscustomobject]@{Standing='UNAVAILABLE';Detail='installed persistent Browser Harness task binding is unavailable';MutationAttempted=$false}
    }
    try {
        $command=if([string]$binding.TaskState -eq 'Running'){'status'}else{'start'}
        $result=Invoke-PersistentBrowserHarnessCarrier $binding $command
        $standing=[string]$result.Receipt.standing
        if($standing -eq 'READY'){
            if(Test-PersistentBrowserHarnessReady){
                return [pscustomobject]@{Standing='READY';Detail='persistent Browser Harness client is ready';MutationAttempted=($command -eq 'start')}
            }
            return [pscustomobject]@{Standing='UNAVAILABLE';Detail='carrier reported READY but exact Browser Harness doctor did not';MutationAttempted=($command -eq 'start')}
        }
        if($standing -eq 'HUMAN_APPROVAL_REQUIRED'){
            return [pscustomobject]@{Standing='HUMAN_APPROVAL_REQUIRED';Detail='Chrome approval is required for the exact persistent Browser Harness client';MutationAttempted=($command -eq 'start')}
        }
        return [pscustomobject]@{Standing='UNAVAILABLE';Detail=('persistent Browser Harness carrier standing: '+$standing);MutationAttempted=($command -eq 'start')}
    } catch {
        return [pscustomobject]@{Standing='UNAVAILABLE';Detail=('persistent Browser Harness carrier '+$_.Exception.GetType().Name+': '+$_.Exception.Message);MutationAttempted=$false}
    }
}

function Invoke-PersistentBrowserHarnessEvaluation([string]$Resource,[string]$Expression) {
    $binding=Get-PersistentBrowserHarnessBinding
    if($null -eq $binding){throw 'persistent Browser Harness binding unavailable'}
    $resourceB64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Resource))
    $expressionB64=[Convert]::ToBase64String([Text.Encoding]::UTF8.GetBytes($Expression))
    $oldResource=[Environment]::GetEnvironmentVariable('ORDIVON_BH_RESOURCE_B64','Process')
    $oldExpression=[Environment]::GetEnvironmentVariable('ORDIVON_BH_EXPRESSION_B64','Process')
    try {
        [Environment]::SetEnvironmentVariable('ORDIVON_BH_RESOURCE_B64',$resourceB64,'Process')
        [Environment]::SetEnvironmentVariable('ORDIVON_BH_EXPRESSION_B64',$expressionB64,'Process')
        $code=@'
import base64
import json
import os

resource = base64.b64decode(os.environ["ORDIVON_BH_RESOURCE_B64"]).decode("utf-8")
expression = base64.b64decode(os.environ["ORDIVON_BH_EXPRESSION_B64"]).decode("utf-8")

def tab_url(tab):
    if isinstance(tab, dict):
        return str(tab.get("url") or "")
    return str(getattr(tab, "url", "") or "")

matches = [tab for tab in list_tabs() if tab_url(tab).rstrip("/") == resource.rstrip("/")]
if len(matches) != 1:
    print(json.dumps({
        "kind": "ordivon.browser-harness-existing-daemon-evaluation",
        "targetCount": len(matches),
        "exceptionDetails": False,
        "value": None,
    }, sort_keys=True))
else:
    switch_tab(matches[0])
    result = cdp(
        "Runtime.evaluate",
        expression=expression,
        awaitPromise=True,
        returnByValue=True,
    )
    payload = result.get("result") if isinstance(result, dict) else None
    print(json.dumps({
        "kind": "ordivon.browser-harness-existing-daemon-evaluation",
        "targetCount": 1,
        "exceptionDetails": bool(result.get("exceptionDetails")) if isinstance(result, dict) else True,
        "value": payload.get("value") if isinstance(payload, dict) else None,
    }, sort_keys=True))
'@
        $raw=Invoke-WithPersistentBrowserHarnessEnvironment $binding {
            @($code | & $binding.BrowserHarnessExe 2>$null)
        }
        if($LASTEXITCODE -ne 0 -or @($raw).Count -eq 0){
            throw 'persistent Browser Harness evaluation failed'
        }
        $value=(@($raw)[-1] | ConvertFrom-Json -ErrorAction Stop)
        if([string]$value.kind -ne 'ordivon.browser-harness-existing-daemon-evaluation'){
            throw 'persistent Browser Harness evaluation receipt kind mismatch'
        }
        return $value
    } finally {
        [Environment]::SetEnvironmentVariable('ORDIVON_BH_RESOURCE_B64',$oldResource,'Process')
        [Environment]::SetEnvironmentVariable('ORDIVON_BH_EXPRESSION_B64',$oldExpression,'Process')
    }
}

function Get-Sha256Text([string]$Text) {
    $sha=[System.Security.Cryptography.SHA256]::Create()
    try {
        $bytes=[Text.Encoding]::UTF8.GetBytes($Text)
        $hash=$sha.ComputeHash($bytes)
        return 'sha256:' + (($hash | ForEach-Object {$_.ToString('x2')}) -join '')
    } finally { $sha.Dispose() }
}

function Emit-Receipt(
    [string]$Standing, [string]$ProviderResource, [string]$Detail,
    [bool]$ProviderEffectAttempted, [string]$EvidenceSeed
) {
    $resource=$null
    if($ProviderResource){$resource=$ProviderResource}
    $evidence=Get-Sha256Text ($EffectId+'|'+$RequestDigest+'|'+$PromptDigest+'|'+$AttachmentManifestDigest+'|'+$Standing+'|'+$EvidenceSeed)
    [ordered]@{
        schemaVersion=1
        kind='ordivon.windows-user-browser-attempt'
        effectId=$EffectId
        standing=$Standing
        providerResource=$resource
        evidenceDigest=$evidence
        detail=$Detail
        providerEffectAttempted=$ProviderEffectAttempted
    } | ConvertTo-Json -Compress
}


function Emit-Classification([string]$Standing,[string]$Detail) {
    [ordered]@{
        schemaVersion=1
        kind='ordivon.windows-user-browser-classification'
        standing=$Standing
        detail=$Detail
        providerEffectAttempted=$false
    } | ConvertTo-Json -Compress
}

function Emit-SessionExport([string]$Standing,[string]$BundleDigest,[int]$CookieCount,[string]$DetailCode) {
    [ordered]@{
        schemaVersion=1
        kind='ordivon.windows-user-browser-session-export'
        standing=$Standing
        bundleDigest=if($BundleDigest){$BundleDigest}else{$null}
        cookieCount=$CookieCount
        detailCode=$DetailCode
        rawCredentialProjected=$false
        providerEffectAttempted=$false
        sendAttempted=$false
    } | ConvertTo-Json -Compress
}

function New-CdpCancellation([int]$TimeoutMs=12000) {
    if($TimeoutMs -lt 1){throw 'CDP timeout must be positive'}
    $cts=[Threading.CancellationTokenSource]::new()
    $cts.CancelAfter($TimeoutMs)
    return $cts
}

function Read-CdpMessage([System.Net.WebSockets.ClientWebSocket]$Socket,[Threading.CancellationToken]$Token) {
    $stream=[IO.MemoryStream]::new()
    try {
        do {
            $buffer=New-Object byte[] 65536
            $segment=[ArraySegment[byte]]::new($buffer)
            $result=$Socket.ReceiveAsync($segment,$Token).GetAwaiter().GetResult()
            if($result.MessageType -eq [System.Net.WebSockets.WebSocketMessageType]::Close){throw 'CDP socket closed'}
            if($result.Count -gt 0){$stream.Write($buffer,0,$result.Count)}
        } while(-not $result.EndOfMessage)
        return [Text.Encoding]::UTF8.GetString($stream.ToArray())
    } finally {$stream.Dispose()}
}

function Invoke-CdpSocketCommand(
    [System.Net.WebSockets.ClientWebSocket]$Socket,[Threading.CancellationToken]$Token,
    [int]$Id,[string]$Method,[object]$Params=$null,[string]$SessionId=$null
) {
    if($null -eq $Params){$Params=@{}}
    $request=[ordered]@{id=$Id;method=$Method;params=$Params}
    if(-not [string]::IsNullOrWhiteSpace($SessionId)){$request['sessionId']=$SessionId}
    $payload=$request | ConvertTo-Json -Compress -Depth 16
    $bytes=[Text.Encoding]::UTF8.GetBytes($payload)
    $segment=[ArraySegment[byte]]::new($bytes)
    $Socket.SendAsync($segment,[System.Net.WebSockets.WebSocketMessageType]::Text,$true,$Token).GetAwaiter().GetResult()
    for($i=0;$i -lt 100;$i++){
        $raw=Read-CdpMessage $Socket $Token
        $value=$raw | ConvertFrom-Json
        if($value.id -eq $Id){
            if($null -ne $value.error){throw ('CDP command failed: '+[string]$value.error.code)}
            return $value.result
        }
    }
    throw 'CDP response deadline exceeded'
}

function Invoke-CdpCommand([string]$WebSocketUrl,[string]$Method,[object]$Params=$null) {
    $socket=[System.Net.WebSockets.ClientWebSocket]::new()
    $socket.Options.SetRequestHeader('Origin','http://localhost')
    $cts=New-CdpCancellation
    $token=$cts.Token
    try {
        $socket.ConnectAsync([Uri]$WebSocketUrl,$token).GetAwaiter().GetResult()
        return Invoke-CdpSocketCommand $socket $token 1 $Method $Params
    } finally {
        try{$cts.Dispose()}catch{}
        try{$socket.Dispose()}catch{}
    }
}

function Invoke-CdpBrowserTargetEvaluation(
    [string]$BrowserWebSocketUrl,[string]$TargetId,[string]$Expression
) {
    $socket=[System.Net.WebSockets.ClientWebSocket]::new()
    $socket.Options.SetRequestHeader('Origin','http://localhost')
    $cts=New-CdpCancellation
    $token=$cts.Token
    $sessionId=$null
    try {
        $socket.ConnectAsync([Uri]$BrowserWebSocketUrl,$token).GetAwaiter().GetResult()
        $attached=Invoke-CdpSocketCommand $socket $token 1 'Target.attachToTarget' @{
            targetId=$TargetId
            flatten=$true
        }
        $sessionId=[string]$attached.sessionId
        if([string]::IsNullOrWhiteSpace($sessionId)){throw 'CDP target attach returned no sessionId'}
        return Invoke-CdpSocketCommand $socket $token 2 'Runtime.evaluate' @{
            expression=$Expression
            awaitPromise=$true
            returnByValue=$true
        } $sessionId
    } finally {
        if(-not [string]::IsNullOrWhiteSpace($sessionId)){
            try{[void](Invoke-CdpSocketCommand $socket $token 3 'Target.detachFromTarget' @{sessionId=$sessionId})}catch{}
        }
        try{$cts.Dispose()}catch{}
        try{$socket.Dispose()}catch{}
    }
}

function Copy-ProfileFile([string]$Source,[string]$Destination) {
    if(-not (Test-Path -LiteralPath $Source -PathType Leaf)){return}
    $parent=Split-Path -Parent $Destination
    New-Item -ItemType Directory -Force -Path $parent | Out-Null
    Copy-Item -LiteralPath $Source -Destination $Destination -Force
}

function Export-PrivateChatSession([string]$ChromeExecutable,[string]$BundlePath,[string]$IngressRoot) {
    if([string]::IsNullOrWhiteSpace($BundlePath) -or [string]::IsNullOrWhiteSpace($IngressRoot)){
        Emit-SessionExport 'EXPORT_FAILED' $null 0 'missing-target'; return
    }
    $rootFull=[IO.Path]::GetFullPath($IngressRoot).TrimEnd('\')
    $bundleFull=[IO.Path]::GetFullPath($BundlePath)
    $sessionRoot=[IO.Path]::GetFullPath((Join-Path $rootFull 'session-continuity')).TrimEnd('\')
    if(-not $bundleFull.StartsWith($sessionRoot+'\',[StringComparison]::OrdinalIgnoreCase)){
        Emit-SessionExport 'EXPORT_FAILED' $null 0 'target-outside-session-root'; return
    }
    if(-not (Test-Path -LiteralPath $ChromeExecutable -PathType Leaf)){
        Emit-SessionExport 'SOURCE_UNAVAILABLE' $null 0 'chrome-unavailable'; return
    }
    $sourceRoot=Join-Path $env:LOCALAPPDATA 'Google\Chrome\User Data'
    $localState=Join-Path $sourceRoot 'Local State'
    if(-not (Test-Path -LiteralPath $localState -PathType Leaf)){
        Emit-SessionExport 'SOURCE_UNAVAILABLE' $null 0 'profile-state-unavailable'; return
    }
    $scratch=Join-Path $env:TEMP ('Ordivon\SessionContinuity\'+[Guid]::NewGuid().ToString('N'))
    $clone=Join-Path $scratch 'UserData'
    $browser=$null
    try {
        New-Item -ItemType Directory -Force -Path $clone | Out-Null
        Copy-ProfileFile $localState (Join-Path $clone 'Local State')
        $state=Get-Content -LiteralPath $localState -Raw -Encoding UTF8 | ConvertFrom-Json
        $profile=[string]$state.profile.last_used
        if([string]::IsNullOrWhiteSpace($profile)){$profile='Default'}
        if($profile -match '[\\/]' -or $profile -eq '.' -or $profile -eq '..'){
            Emit-SessionExport 'SOURCE_UNAVAILABLE' $null 0 'profile-identity-invalid'; return
        }
        $sourceProfile=Join-Path $sourceRoot $profile
        $cloneProfile=Join-Path $clone $profile
        foreach($relative in @('Preferences','Secure Preferences','Network\Cookies','Network\Cookies-wal','Network\Cookies-shm')){
            Copy-ProfileFile (Join-Path $sourceProfile $relative) (Join-Path $cloneProfile $relative)
        }
        if(-not (Test-Path -LiteralPath (Join-Path $cloneProfile 'Network\Cookies') -PathType Leaf)){
            Emit-SessionExport 'NO_SESSION_STATE' $null 0 'cookie-store-unavailable'; return
        }
        $args=@(
            '--headless=new',
            '--disable-gpu',
            '--no-first-run',
            '--no-default-browser-check',
            '--disable-background-networking',
            '--disable-quic',
            '--remote-debugging-address=127.0.0.1',
            '--remote-debugging-port=0',
            ('--user-data-dir='+$clone),
            ('--profile-directory='+$profile),
            ('--proxy-server='+$ProxyUrl),
            '--proxy-bypass-list=<-loopback>',
            '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
            'about:blank'
        )
        $browser=Start-Process -FilePath $ChromeExecutable -ArgumentList $args -PassThru -WindowStyle Hidden
        $activePort=Join-Path $clone 'DevToolsActivePort'
        $deadline=(Get-Date).AddSeconds(20)
        while((Get-Date) -lt $deadline -and -not (Test-Path -LiteralPath $activePort -PathType Leaf)){Start-Sleep -Milliseconds 200}
        if(-not (Test-Path -LiteralPath $activePort -PathType Leaf)){
            Emit-SessionExport 'EXPORT_FAILED' $null 0 'cdp-unavailable'; return
        }
        $portLine=@(Get-Content -LiteralPath $activePort -Encoding ASCII)[0]
        $port=0
        if(-not [int]::TryParse([string]$portLine,[ref]$port) -or $port -lt 1){
            Emit-SessionExport 'EXPORT_FAILED' $null 0 'cdp-port-invalid'; return
        }
        try {
            $targets=@(Invoke-RestMethod -Uri ('http://127.0.0.1:'+$port+'/json/list') -TimeoutSec 5)
        } catch {
            Emit-SessionExport 'EXPORT_FAILED' $null 0 'cdp-target-list-failed'; return
        }
        $target=$targets | Where-Object {$_.type -eq 'page' -and $_.webSocketDebuggerUrl} | Select-Object -First 1
        if($null -eq $target){Emit-SessionExport 'EXPORT_FAILED' $null 0 'cdp-page-unavailable'; return}
        $cookies=$null
        try {
            $cookies=@((Invoke-CdpCommand ([string]$target.webSocketDebuggerUrl) 'Storage.getCookies').cookies)
        } catch {
            try {
                $cookies=@((Invoke-CdpCommand ([string]$target.webSocketDebuggerUrl) 'Network.getAllCookies').cookies)
            } catch {
                Emit-SessionExport 'EXPORT_FAILED' $null 0 'cdp-cookie-read-failed'; return
            }
        }
        $eligible=@($cookies | Where-Object {
            $d=([string]$_.domain).TrimStart('.').ToLowerInvariant()
            $d -eq 'chatgpt.com' -or $d.EndsWith('.chatgpt.com') -or $d -eq 'openai.com' -or $d.EndsWith('.openai.com')
        })
        if($eligible.Count -eq 0){Emit-SessionExport 'NO_SESSION_STATE' $null 0 'no-eligible-state'; return}
        New-Item -ItemType Directory -Force -Path (Split-Path -Parent $bundleFull) | Out-Null
        $payload=[ordered]@{schemaVersion=1;kind='ordivon.private-browser-session-state';cookies=$eligible}
        $json=$payload | ConvertTo-Json -Compress -Depth 12
        [IO.File]::WriteAllText($bundleFull,$json,[Text.UTF8Encoding]::new($false))
        $digest='sha256:'+(Get-FileHash -LiteralPath $bundleFull -Algorithm SHA256).Hash.ToLowerInvariant()
        Emit-SessionExport 'EXPORTED' $digest $eligible.Count 'ok'
    } catch {
        Emit-SessionExport 'EXPORT_FAILED' $null 0 $_.Exception.GetType().Name
    } finally {
        if($null -ne $browser){try{Stop-Process -Id $browser.Id -Force -ErrorAction SilentlyContinue}catch{}}
        Start-Sleep -Milliseconds 300
        try{Remove-Item -LiteralPath $scratch -Recurse -Force -ErrorAction SilentlyContinue}catch{}
    }
}

function Emit-OutputObservation(
    [string]$Standing,[string]$ProviderResource,[string]$Detail,[string]$AssistantOutput,
    [object]$TurnObservation=$null
) {
    $output=$null
    $outputDigest=$null
    if(-not [string]::IsNullOrEmpty($AssistantOutput)){$output=$AssistantOutput;$outputDigest=Get-Sha256Text $AssistantOutput}
    $userMessageId=$null
    $assistantMessageId=$null
    $requestId=$null
    $turnTraceId=$null
    $conversationId=$null
    if($null -ne $TurnObservation){
        $userMessageId=[string]$TurnObservation.userMessageId
        $assistantMessageId=[string]$TurnObservation.assistantMessageId
        $requestId=[string]$TurnObservation.requestId
        $turnTraceId=[string]$TurnObservation.turnTraceId
        $conversationId=[string]$TurnObservation.conversationId
    }
    $turnSeed=($conversationId+'|'+$userMessageId+'|'+$assistantMessageId+'|'+$requestId+'|'+$turnTraceId)
    $evidence=Get-Sha256Text ($EffectId+'|'+$RequestDigest+'|'+$PromptDigest+'|'+$TargetResource+'|'+$Standing+'|'+$outputDigest+'|'+$turnSeed)
    [ordered]@{
        schemaVersion=1
        kind='ordivon.windows-user-browser-output-observation'
        effectId=$EffectId
        targetResource=$TargetResource
        observedResource=$ProviderResource
        standing=$Standing
        detail=$Detail
        expectedPromptDigest=$PromptDigest
        assistantOutput=$output
        assistantOutputDigest=$outputDigest
        observationSource=if($null -ne $TurnObservation){'first-party-conversation-api'}else{$null}
        providerConversationId=if([string]::IsNullOrWhiteSpace($conversationId)){$null}else{$conversationId}
        userMessageId=if([string]::IsNullOrWhiteSpace($userMessageId)){$null}else{$userMessageId}
        assistantMessageId=if([string]::IsNullOrWhiteSpace($assistantMessageId)){$null}else{$assistantMessageId}
        requestId=if([string]::IsNullOrWhiteSpace($requestId)){$null}else{$requestId}
        turnTraceId=if([string]::IsNullOrWhiteSpace($turnTraceId)){$null}else{$turnTraceId}
        evidenceDigest=$evidence
        providerEffectAttempted=$false
        composerFilled=$false
        sendAttempted=$false
    } | ConvertTo-Json -Compress -Depth 8
}

function Emit-ReleaseReceipt([string]$Standing,[string]$ProviderResource,[string]$Detail) {
    $evidence=Get-Sha256Text ($EffectId+'|'+$TargetResource+'|'+$Standing+'|'+$ProviderResource)
    [ordered]@{
        schemaVersion=1
        kind='ordivon.windows-user-browser-release'
        effectId=$EffectId
        targetResource=$TargetResource
        observedResource=$ProviderResource
        standing=$Standing
        detail=$Detail
        evidenceDigest=$evidence
        providerEffectAttempted=$false
        sendAttempted=$false
    } | ConvertTo-Json -Compress
}

function Get-Root([System.Diagnostics.Process]$Process) {
    return [System.Windows.Automation.AutomationElement]::FromHandle([IntPtr]$Process.MainWindowHandle)
}

function Get-EditById($Root,[string]$AutomationId) {
    $cond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::AutomationIdProperty,$AutomationId)
    return $Root.FindFirst([System.Windows.Automation.TreeScope]::Descendants,$cond)
}

function Get-WebRoot($Root) {
    return Get-EditById $Root 'RootWebArea'
}

function Get-ElementKey($Element) {
    if($null -eq $Element){return $null}
    try{return (@($Element.GetRuntimeId()) -join '.')}catch{return $null}
}

function Normalize-ComposerText([string]$Value) {
    if($null -eq $Value){return $null}
    $crlf=([string][char]13)+([string][char]10)
    return $Value.Replace($crlf,[string][char]10).Replace([string][char]13,[string][char]10)
}

function Get-ComposerText($Element) {
    $pattern=$null
    if(-not $Element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){return $null}
    try{return [string]([System.Windows.Automation.ValuePattern]$pattern).Current.Value}catch{return $null}
}

function Get-Composer($Root) {
    $legacy=Get-EditById $Root 'prompt-textarea'
    if($null -ne $legacy -and $legacy.Current.IsEnabled -and $legacy.Current.IsKeyboardFocusable){return $legacy}
    $web=Get-WebRoot $Root
    if($null -eq $web){return $null}
    $cond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Edit)
    $edits=$web.FindAll([System.Windows.Automation.TreeScope]::Descendants,$cond)
    $usable=New-Object System.Collections.Generic.List[object]
    for($i=0;$i -lt $edits.Count;$i++){
        $candidate=$edits.Item($i)
        if(-not $candidate.Current.IsEnabled -or -not $candidate.Current.IsKeyboardFocusable){continue}
        $pattern=$null
        if($candidate.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){$usable.Add($candidate)}
    }
    if($usable.Count -eq 1){return $usable[0]}
    return $null
}

function Set-ComposerTextFresh($Browser,[string]$Value,[string]$Purpose,[int]$MaxAttempts=12) {
    $errors=New-Object System.Collections.Generic.List[string]
    for($attempt=1;$attempt -le $MaxAttempts;$attempt++){
        $element=$null
        try {
            $root=Get-Root $Browser
            $element=Get-Composer $root
        } catch {
            $errors.Add(('reacquire-'+$attempt+':'+$_.Exception.GetType().Name))
        }
        if($null -eq $element){
            if($attempt -lt $MaxAttempts){Start-Sleep -Milliseconds 200}
            continue
        }
        try {
            $pattern=$null
            if(-not $element.TryGetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern,[ref]$pattern)){
                $errors.Add(('attempt-'+$attempt+':ValuePattern-unsupported'))
            } else {
                ([System.Windows.Automation.ValuePattern]$pattern).SetValue($Value)
                Start-Sleep -Milliseconds 100
                $observed=[string]([System.Windows.Automation.ValuePattern]$pattern).Current.Value
                if((Normalize-ComposerText $observed) -eq (Normalize-ComposerText $Value)){
                    return $element
                }
                $errors.Add(('attempt-'+$attempt+':readback-mismatch'))
            }
        } catch {
            $errors.Add(('attempt-'+$attempt+':'+$_.Exception.GetType().Name+':'+$_.Exception.Message))
        }
        if($attempt -lt $MaxAttempts){Start-Sleep -Milliseconds 200}
    }
    throw ($Purpose+' failed after fresh-element retries: '+(($errors.ToArray()) -join ' | '))
}

function Test-AccountChooser($Root) {
    $buttonCond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Button)
    $buttons=$Root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$buttonCond)
    for($i=0;$i -lt [Math]::Min($buttons.Count,2000);$i++){
        $name=[string]$buttons.Item($i).Current.Name
        # Current ChatGPT account-choice surfaces expose the remembered account as a button whose
        # accessible name contains the account e-mail.  Treat this as an authentication boundary,
        # not as a composer-readiness condition, and never activate it automatically.
        if($name -match '(?i)[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}') { return $true }
    }
    return $false
}

function Get-ChatGptPageState($Root) {
    $names=Read-AllNames $Root
    if($names -match '(?i)ERR_PROXY_CONNECTION_FAILED|ERR_TUNNEL_CONNECTION_FAILED|ERR_CONNECTION_REFUSED'){
        return [pscustomobject]@{Standing='NETWORK_UNAVAILABLE';Composer=$null;Detail='provider proxy/network error page observed'}
    }
    if($names -match '(?i)cloudflare|just a moment|security check|verify you are human'){
        return [pscustomobject]@{Standing='CHALLENGE_GATED';Composer=$null;Detail='provider challenge observed before effect'}
    }
    $composer=Get-Composer $Root
    if($null -ne $composer){
        return [pscustomobject]@{Standing='READY';Composer=$composer;Detail='authenticated ChatGPT composer available'}
    }
    if((Test-AccountChooser $Root) -or $names -match '(?i)log in|sign up|choose an account|select an account|another account|create account|欢迎回来|选择一个账户|登录至另一个账户|创建账户'){
        return [pscustomobject]@{Standing='AUTH_REQUIRED';Composer=$null;Detail='ChatGPT authentication or account selection required'}
    }
    return [pscustomobject]@{Standing='WAIT';Composer=$null;Detail='ChatGPT page not yet ready'}
}

function Wait-ForChatGptPage($Browser,[int]$Seconds=75) {
    $deadline=(Get-Date).AddSeconds($Seconds)
    while((Get-Date) -lt $deadline){
        $root=Get-Root $Browser
        $state=Get-ChatGptPageState $root
        if($state.Standing -ne 'WAIT'){
            return [pscustomobject]@{Standing=$state.Standing;Composer=$state.Composer;Root=$root;Detail=$state.Detail}
        }
        Start-Sleep -Milliseconds 750
    }
    return [pscustomobject]@{Standing='TIMEOUT';Composer=$null;Root=(Get-Root $Browser);Detail='ChatGPT composer readiness deadline exceeded'}
}

function Read-AllNames($Root) {
    $all=$Root.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
    $values=New-Object System.Collections.Generic.List[string]
    for($i=0;$i -lt [Math]::Min($all.Count,6000);$i++){
        $name=[string]$all.Item($i).Current.Name
        if(-not [string]::IsNullOrWhiteSpace($name)){$values.Add($name)}
    }
    return ($values -join [Environment]::NewLine)
}

function Get-AddressValue($Root) {
    $address=Get-EditById $Root 'view_1012'
    if($null -eq $address){return $null}
    try {
        $vp=$address.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
        return [string]$vp.Current.Value
    } catch { return $null }
}

function Test-CanonicalChatGptComposeAddress([string]$Address) {
    if([string]::IsNullOrWhiteSpace($Address)){return $false}
    $value=$Address.Trim().TrimEnd('/')
    return $value -in @('https://chatgpt.com','chatgpt.com')
}

function Get-CanonicalChatGptRootNavigationChoice($Root) {
    $listCond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,
        [System.Windows.Automation.ControlType]::ListItem)
    $items=$Root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$listCond)
    $matches=New-Object System.Collections.Generic.List[object]
    $prefix='https://chatgpt.com'
    for($i=0;$i -lt $items.Count;$i++){
        $name=([string]$items.Item($i).Current.Name).Trim()
        # Chrome exposes the destination first in the canonical URL suggestion. Require the
        # root URL to terminate at a delimiter so /c/*, ?temporary-chat=true and search/history
        # suggestions cannot be mistaken for a durable new-conversation entry point.
        if(-not $name.StartsWith($prefix,[StringComparison]::OrdinalIgnoreCase)){continue}
        $rest=$name.Substring($prefix.Length)
        if($rest.StartsWith('/')){$rest=$rest.Substring(1)}
        if(
            $rest.Length -eq 0 -or
            [char]::IsWhiteSpace($rest[0]) -or
            $rest[0] -eq ',' -or
            $rest[0] -eq [char]0xFF0C
        ){$matches.Add($items.Item($i))}
    }
    if($matches.Count -eq 1){return $matches[0]}
    return $null
}


function Invoke-UiElement($Element,[string]$Purpose) {
    $pattern=$null
    if($Element.TryGetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern,[ref]$pattern)){
        ([System.Windows.Automation.InvokePattern]$pattern).Invoke()
        return 'InvokePattern'
    }
    $pattern=$null
    if($Element.TryGetCurrentPattern([System.Windows.Automation.ExpandCollapsePattern]::Pattern,[ref]$pattern)){
        $expand=[System.Windows.Automation.ExpandCollapsePattern]$pattern
        if($expand.Current.ExpandCollapseState -ne [System.Windows.Automation.ExpandCollapseState]::Expanded){
            $expand.Expand()
        }
        return 'ExpandCollapsePattern'
    }
    $pattern=$null
    if($Element.TryGetCurrentPattern([System.Windows.Automation.SelectionItemPattern]::Pattern,[ref]$pattern)){
        ([System.Windows.Automation.SelectionItemPattern]$pattern).Select()
        return 'SelectionItemPattern'
    }
    $pattern=$null
    if($Element.TryGetCurrentPattern([System.Windows.Automation.LegacyIAccessiblePattern]::Pattern,[ref]$pattern)){
        ([System.Windows.Automation.LegacyIAccessiblePattern]$pattern).DoDefaultAction()
        return 'LegacyIAccessiblePattern'
    }
    $supported=@($Element.GetSupportedPatterns() | ForEach-Object {[string]$_.ProgrammaticName}) -join ','
    throw ($Purpose+' control exposes no supported activation pattern; supported='+$supported)
}

function Get-UploadControl($Root) {
    $all=$Root.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
    $best=$null
    $bestScore=-1
    for($i=0;$i -lt [Math]::Min($all.Count,6000);$i++){
        $item=$all.Item($i)
        $name=[string]$item.Current.Name
        $id=[string]$item.Current.AutomationId
        $type=$item.Current.ControlType
        if($type -ne [System.Windows.Automation.ControlType]::Button -and $type -ne [System.Windows.Automation.ControlType]::MenuItem){continue}
        if($id -notmatch '(?i)attach|upload|composer-plus' -and $name -notmatch '(?i)attach|add photos.*files|upload.*file|add.*file'){continue}
        $score=0
        if($type -eq [System.Windows.Automation.ControlType]::MenuItem){$score+=50}
        if($name -match '(?i)add photos.*files|upload.*file|attach.*file|add.*file'){$score+=100}
        if($id -match '(?i)attach|upload'){$score+=40}
        if($id -match '(?i)composer-plus'){$score+=10}
        if($score -gt $bestScore){$best=$item;$bestScore=$score}
    }
    if($null -ne $best){return $best}
    $web=Get-WebRoot $Root
    $composer=Get-Composer $Root
    if($null -eq $web -or $null -eq $composer){return $null}
    $composerKey=Get-ElementKey $composer
    if([string]::IsNullOrWhiteSpace($composerKey)){return $null}
    $webAll=$web.FindAll([System.Windows.Automation.TreeScope]::Descendants,[System.Windows.Automation.Condition]::TrueCondition)
    $index=-1
    for($i=0;$i -lt [Math]::Min($webAll.Count,6000);$i++){if((Get-ElementKey $webAll.Item($i)) -eq $composerKey){$index=$i;break}}
    if($index -lt 0){return $null}
    $cr=$composer.Current.BoundingRectangle
    for($i=$index-1;$i -ge [Math]::Max(0,$index-12);$i--){
        $candidate=$webAll.Item($i)
        if($candidate.Current.ControlType -ne [System.Windows.Automation.ControlType]::Button){continue}
        if(-not $candidate.Current.IsEnabled){continue}
        $br=$candidate.Current.BoundingRectangle
        if($br.Width -le 0 -or $br.Height -le 0){continue}
        $dy=[Math]::Abs(($br.Y+$br.Height/2)-($cr.Y+$cr.Height/2))
        if($dy -le [Math]::Max(90,$cr.Height*2) -and $br.X -le ($cr.X+40)){return $candidate}
    }
    return $null
}

function Get-SendControl($Root,$Composer) {
    $buttonCond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Button)
    $buttons=$Root.FindAll([System.Windows.Automation.TreeScope]::Descendants,$buttonCond)
    for($i=0;$i -lt $buttons.Count;$i++){
        $b=$buttons.Item($i)
        $id=[string]$b.Current.AutomationId
        $name=[string]$b.Current.Name
        if($id -eq 'composer-submit-button' -or $name -match '(?i)^send|send prompt|submit'){return $b}
    }
    if($null -eq $Composer){return $null}
    $cr=$Composer.Current.BoundingRectangle
    $candidate=$null
    $right=-1.0
    for($i=0;$i -lt $buttons.Count;$i++){
        $b=$buttons.Item($i)
        if(-not $b.Current.IsEnabled){continue}
        $br=$b.Current.BoundingRectangle
        if($br.Width -le 0 -or $br.Height -le 0){continue}
        $dy=[Math]::Abs(($br.Y+$br.Height/2)-($cr.Y+$cr.Height/2))
        if($dy -gt [Math]::Max(90,$cr.Height*2)){continue}
        if($br.X -lt ($cr.X+$cr.Width*0.55)){continue}
        if($br.X -gt $right){$candidate=$b;$right=$br.X}
    }
    return $candidate
}

function Get-FileDialog() {
    $desktop=[System.Windows.Automation.AutomationElement]::RootElement
    $cond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Window)
    $windows=$desktop.FindAll([System.Windows.Automation.TreeScope]::Descendants,$cond)
    for($i=0;$i -lt [Math]::Min($windows.Count,300);$i++){
        $window=$windows.Item($i)
        $name=[string]$window.Current.Name
        if($name -match '(?i)^open$|choose.*file|select.*file|file upload'){ return $window }
        $fileEdit=Get-EditById $window '1148'
        $openButton=Get-EditById $window '1'
        if($null -ne $fileEdit -and $null -ne $openButton){return $window}
    }
    return $null
}

function Set-FileDialogPath($Dialog,[string]$Path) {
    $editCond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Edit)
    $edits=$Dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants,$editCond)
    $fileEdit=$null
    for($i=0;$i -lt $edits.Count;$i++){
        $candidate=$edits.Item($i)
        $id=[string]$candidate.Current.AutomationId
        $name=[string]$candidate.Current.Name
        if($id -eq '1148' -or $name -match '(?i)file name'){ $fileEdit=$candidate; break }
    }
    if($null -eq $fileEdit -and $edits.Count -gt 0){$fileEdit=$edits.Item($edits.Count-1)}
    if($null -eq $fileEdit){throw 'file dialog path editor unavailable'}
    $fileEdit.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue($Path)

    $buttonCond=[System.Windows.Automation.PropertyCondition]::new(
        [System.Windows.Automation.AutomationElement]::ControlTypeProperty,[System.Windows.Automation.ControlType]::Button)
    $buttons=$Dialog.FindAll([System.Windows.Automation.TreeScope]::Descendants,$buttonCond)
    $open=$null
    for($i=0;$i -lt $buttons.Count;$i++){
        $candidate=$buttons.Item($i)
        $id=[string]$candidate.Current.AutomationId
        $name=[string]$candidate.Current.Name
        if($id -eq '1' -or $name -match '(?i)^open$|^choose$|^select$'){ $open=$candidate; break }
    }
    if($null -eq $open){throw 'file dialog Open control unavailable'}
    $script:providerEffectAttempted=$true
    Invoke-UiElement $open 'file dialog Open' | Out-Null
}

function Upload-ExactAttachment($Browser,$Root,[string]$Path,[string]$PresentationName) {
    $control=Get-UploadControl $Root
    if($null -eq $control){throw 'attachment control unavailable before provider effect'}
    Invoke-UiElement $control 'attachment entry' | Out-Null
    Start-Sleep -Milliseconds 700
    $dialog=Get-FileDialog
    if($null -eq $dialog){
        $root2=Get-Root $Browser
        $menu=Get-UploadControl $root2
        if($null -ne $menu){
            try{Invoke-UiElement $menu 'attachment upload menu' | Out-Null}catch{}
            Start-Sleep -Milliseconds 700
            $dialog=Get-FileDialog
        }
    }
    if($null -eq $dialog){throw 'attachment file dialog unavailable'}
    Set-FileDialogPath $dialog $Path
    $deadline=(Get-Date).AddSeconds(25)
    while((Get-Date) -lt $deadline){
        Start-Sleep -Milliseconds 500
        $root2=Get-Root $Browser
        $names=Read-AllNames $root2
        if($names -match [regex]::Escape($PresentationName)){return}
    }
    throw 'attachment upload was not visibly acknowledged by provider UI'
}

function Get-CanonicalChatResource([string]$Address) {
    if([string]::IsNullOrWhiteSpace($Address)){return $null}
    $value=$Address.Trim()
    if($value -match '^(?:https://)?chatgpt\.com/c/([^/?#\s]+)'){
        $conversationId=$Matches[1]
        if($conversationId.StartsWith('WEB:')){return $null}
        if($conversationId -notmatch '^[A-Za-z0-9_-]{8,256}$'){return $null}
        return 'https://chatgpt.com/c/' + $conversationId
    }
    return $null
}

function Find-BrowserForResource([string]$Resource) {
    $matches=New-Object System.Collections.Generic.List[object]
    $windows=@(Get-Process chrome -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0})
    foreach($candidate in $windows){
        try {
            $candidateRoot=Get-Root $candidate
            $candidateResource=Get-CanonicalChatResource (Get-AddressValue $candidateRoot)
            if($candidateResource -eq $Resource){$matches.Add($candidate)}
        } catch {}
    }
    return $matches.ToArray()
}

function Get-DevToolsBrowserEndpoint {
    $activePort=Join-Path $env:LOCALAPPDATA 'Google\Chrome\User Data\DevToolsActivePort'
    if(-not (Test-Path -LiteralPath $activePort -PathType Leaf)){return $null}
    $lines=@(Get-Content -LiteralPath $activePort -Encoding ASCII -ErrorAction SilentlyContinue)
    if($lines.Count -lt 2){return $null}
    $port=0
    if(-not [int]::TryParse([string]$lines[0],[ref]$port) -or $port -lt 1){return $null}
    $wsPath=[string]$lines[1]
    if($wsPath -notmatch '^/devtools/browser/[A-Za-z0-9._-]+$'){return $null}
    try {
        $chromeIds=@(Get-CimInstance Win32_Process -Filter "name='chrome.exe'" -ErrorAction Stop | ForEach-Object {[int]$_.ProcessId})
        if($chromeIds.Count -eq 0){return $null}
        $listeners=@(Get-NetTCPConnection -State Listen -LocalPort $port -ErrorAction Stop | Where-Object {
            ($_.LocalAddress -eq '127.0.0.1' -or $_.LocalAddress -eq '::1') -and
            $chromeIds -contains [int]$_.OwningProcess
        })
        if($listeners.Count -eq 0){return $null}
    } catch {
        return $null
    }
    return ('ws://127.0.0.1:'+$port+$wsPath)
}

function Get-DevToolsPageTargets {
    $activePort=Join-Path $env:LOCALAPPDATA 'Google\Chrome\User Data\DevToolsActivePort'
    if(-not (Test-Path -LiteralPath $activePort -PathType Leaf)){return @()}
    $lines=@(Get-Content -LiteralPath $activePort -Encoding ASCII -ErrorAction SilentlyContinue)
    if($lines.Count -lt 1){return @()}
    $port=0
    if(-not [int]::TryParse([string]$lines[0],[ref]$port) -or $port -lt 1){return @()}

    try {
        $httpTargets=@(Invoke-RestMethod -Uri ('http://127.0.0.1:'+$port+'/json/list') -TimeoutSec 3)
        $usable=@($httpTargets | Where-Object {
            [string]$_.type -eq 'page' -and
            -not [string]::IsNullOrWhiteSpace([string]$_.webSocketDebuggerUrl)
        })
        if($usable.Count -gt 0){return $usable}
    } catch {}

    $browserWs=Get-DevToolsBrowserEndpoint
    if([string]::IsNullOrWhiteSpace($browserWs)){return @()}
    try {
        $result=Invoke-CdpCommand $browserWs 'Target.getTargets'
    } catch {
        return @()
    }
    $targets=New-Object System.Collections.Generic.List[object]
    foreach($target in @($result.targetInfos)){
        if([string]$target.type -ne 'page' -or [string]::IsNullOrWhiteSpace([string]$target.targetId)){continue}
        $targets.Add([pscustomobject]@{
            type=[string]$target.type
            url=[string]$target.url
            targetId=[string]$target.targetId
            webSocketDebuggerUrl=$null
            browserWebSocketUrl=$browserWs
        })
    }
    return $targets.ToArray()
}

function Get-FirstPartyDevToolsTargets([string]$Resource) {
    $matches=New-Object System.Collections.Generic.List[object]
    foreach($target in @(Get-DevToolsPageTargets)){
        $candidate=Get-CanonicalChatResource ([string]$target.url)
        if($candidate -eq $Resource){$matches.Add($target)}
    }
    return $matches.ToArray()
}

function Test-FirstPartyTurnObserverAvailable {
    return (Test-PersistentBrowserHarnessReady)
}

function Get-FirstPartyTurnObservation([string]$Resource,[string]$ExpectedEffectId) {
    if($Resource -notmatch '^https://chatgpt\.com/c/([^/?#\s]+)$'){
        return [pscustomobject]@{
            standing='TARGET_RESOURCE_MISMATCH';detail='target provider resource is not one canonical ChatGPT conversation'
            assistantOutput=$null;conversationId=$null;userMessageId=$null;assistantMessageId=$null;requestId=$null;turnTraceId=$null
        }
    }
    $conversationId=$Matches[1]
    $cidJson=ConvertTo-Json $conversationId -Compress
    $effectMarkerJson=ConvertTo-Json ('EFFECT_ID='+$ExpectedEffectId) -Compress
    $expression=@"
(async () => {
  const conversationId = $cidJson;
  const effectMarker = $effectMarkerJson;
  const empty = (standing, detail) => ({
    standing, detail, assistantOutput: null, conversationId,
    userMessageId: null, assistantMessageId: null, requestId: null, turnTraceId: null
  });
  const messageText = (message) => {
    if (!message || !message.content) return "";
    const parts = Array.isArray(message.content.parts) ? message.content.parts : [];
    return parts.filter((value) => typeof value === "string").join("\n").trim();
  };
  const domText = (element) => {
    if (!element) return "";
    const value = typeof element.innerText === "string" ? element.innerText :
      (typeof element.textContent === "string" ? element.textContent : "");
    return value.trim();
  };
  const domRole = (unit) => {
    if (!unit || typeof unit.getAttribute !== "function") return null;
    const key = String(unit.getAttribute("data-content-search-unit-key") || "");
    const match = key.match(/:(user|assistant)$/);
    return match ? match[1] : null;
  };
  const domMessageId = (unit) => {
    if (!unit || typeof unit.getAttribute !== "function") return null;
    const raw = String(unit.getAttribute("data-chatgpt-search-message-ids") || "").trim();
    if (!raw) return null;
    const ids = raw.split(/\s+/).filter(Boolean);
    return ids.length ? ids[ids.length - 1] : null;
  };
  const domTurnState = (turn) => {
    if (!turn || typeof turn.getAttribute !== "function") return null;
    let state = turn.getAttribute("data-talvt-turn-state");
    if (!state && typeof turn.closest === "function") {
      const ancestor = turn.closest("[data-talvt-turn-state]");
      if (ancestor && typeof ancestor.getAttribute === "function") {
        state = ancestor.getAttribute("data-talvt-turn-state");
      }
    }
    if (!state && typeof turn.querySelector === "function") {
      const descendant = turn.querySelector("[data-talvt-turn-state]");
      if (descendant && typeof descendant.getAttribute === "function") {
        state = descendant.getAttribute("data-talvt-turn-state");
      }
    }
    return state ? String(state) : null;
  };
  const observeDom = (apiDetail) => {
    if (typeof document === "undefined" || !document || typeof document.querySelectorAll !== "function") {
      return empty("FIRST_PARTY_OBSERVER_UNAVAILABLE", apiDetail);
    }
    const turns = Array.from(document.querySelectorAll("[data-content-search-turn-key]") || []);
    const matches = [];
    for (const turn of turns) {
      if (!turn || typeof turn.querySelectorAll !== "function") continue;
      const units = Array.from(turn.querySelectorAll("[data-content-search-unit-key]") || []);
      const users = units.filter((unit) => domRole(unit) === "user");
      for (const user of users) {
        const exact = domText(user).split(/\r?\n/).some((line) => line.trim() === effectMarker);
        if (exact) matches.push({turn, user, units});
      }
    }
    if (matches.length === 0) {
      return empty("EXPECTED_USER_TURN_NOT_VISIBLE", "exact effect user turn is absent from first-party rendered conversation DOM");
    }
    if (matches.length !== 1) {
      return empty("EXPECTED_USER_TURN_AMBIGUOUS", "exact effect user turn is duplicated in first-party rendered conversation DOM");
    }
    const match = matches[0];
    const userMessageId = domMessageId(match.user);
    const assistants = match.units.filter((unit) => domRole(unit) === "assistant");
    if (assistants.length === 0) {
      const value = empty("ASSISTANT_OUTPUT_NOT_COMPLETE", "causal assistant turn has not appeared in first-party rendered conversation DOM");
      value.userMessageId = userMessageId;
      return value;
    }
    const assistant = assistants[assistants.length - 1];
    const state = domTurnState(match.turn);
    const assistantMessageId = domMessageId(assistant);
    const base = {
      conversationId,
      userMessageId,
      assistantMessageId,
      requestId: null,
      turnTraceId: null
    };
    if (state !== "complete") {
      return {...base, standing: "ASSISTANT_OUTPUT_NOT_COMPLETE", detail: "causal rendered turn is not terminal", assistantOutput: null};
    }
    let body = null;
    if (assistant && typeof assistant.querySelector === "function") {
      body = assistant.querySelector('[data-markdown-text-style="assistant-message"]');
    }
    const text = domText(body || assistant);
    if (!text) {
      return {...base, standing: "ASSISTANT_OUTPUT_EMPTY", detail: "causal rendered assistant turn is complete but text is empty", assistantOutput: null};
    }
    return {
      ...base,
      standing: "CAPTURED",
      detail: "causal assistant turn captured from first-party rendered conversation DOM after API read was unavailable",
      assistantOutput: text
    };
  };
  try {
    const response = await fetch(
      "/backend-api/conversation/" + encodeURIComponent(conversationId),
      {method: "GET", credentials: "same-origin", cache: "no-store"}
    );
    if (!response.ok) return observeDom("conversation-read-http-" + response.status);
    const conversation = await response.json();
    const mapping = conversation && conversation.mapping;
    if (!mapping || typeof mapping !== "object") {
      return observeDom("conversation-mapping-unavailable");
    }
    const entries = Object.entries(mapping);
    const users = entries.filter(([id, node]) => {
      const message = node && node.message;
      return message && message.author && message.author.role === "user" &&
        messageText(message).split(/\r?\n/).some((line) => line.trim() === effectMarker);
    });
    if (users.length === 0) return empty("EXPECTED_USER_TURN_NOT_VISIBLE", "exact effect user turn is absent from first-party conversation data");
    if (users.length !== 1) return empty("EXPECTED_USER_TURN_AMBIGUOUS", "exact effect user turn is duplicated in first-party conversation data");
    const userMessageId = users[0][0];
    const descendsFrom = (candidateId, ancestorId) => {
      const seen = new Set();
      let currentId = candidateId;
      for (let depth = 0; depth < 512; depth += 1) {
        if (!currentId || seen.has(currentId)) return false;
        if (currentId === ancestorId) return true;
        seen.add(currentId);
        const current = mapping[currentId];
        currentId = current && typeof current.parent === "string" ? current.parent : null;
      }
      return false;
    };
    const activeNodeId = typeof conversation.current_node === "string" ? conversation.current_node : null;
    const assistants = entries
      .filter(([id, node]) => {
        const message = node && node.message;
        return id !== userMessageId &&
          message && message.author && message.author.role === "assistant" &&
          descendsFrom(id, userMessageId) &&
          (!activeNodeId || descendsFrom(activeNodeId, id));
      })
      .map(([id, node]) => ({id, message: node.message, text: messageText(node.message)}))
      .sort((a, b) => {
        const ac = Number(a.message.create_time || 0);
        const bc = Number(b.message.create_time || 0);
        if (ac !== bc) return ac - bc;
        return String(a.id).localeCompare(String(b.id));
      });
    if (assistants.length === 0) {
      const value = empty("ASSISTANT_OUTPUT_NOT_COMPLETE", "causal assistant turn has not appeared in first-party conversation data");
      value.userMessageId = userMessageId;
      return value;
    }
    // Message status can finish before the complete assistant turn ends.
    // Only the most recent causal assistant with end_turn=true closes the turn.
    const candidate = assistants[assistants.length - 1];
    const metadata = candidate.message && candidate.message.metadata && typeof candidate.message.metadata === "object"
      ? candidate.message.metadata : {};
    const base = {
      conversationId,
      userMessageId,
      assistantMessageId: candidate.id,
      requestId: typeof metadata.request_id === "string" ? metadata.request_id : null,
      turnTraceId: typeof metadata.turn_trace_id === "string" ? metadata.turn_trace_id :
        (typeof metadata.turnTraceId === "string" ? metadata.turnTraceId : null)
    };
    if (candidate.message.end_turn !== true) {
      return {...base, standing: "ASSISTANT_OUTPUT_NOT_COMPLETE", detail: "causal assistant turn is not terminal", assistantOutput: null};
    }
    if (!candidate.text) {
      return {...base, standing: "ASSISTANT_OUTPUT_EMPTY", detail: "causal assistant turn is complete but text is empty", assistantOutput: null};
    }
    return {...base, standing: "CAPTURED", detail: "causal assistant turn captured from first-party conversation data", assistantOutput: candidate.text};
  } catch (error) {
    return observeDom("conversation-read-exception-" + (error && error.name ? error.name : "Error"));
  }
})()
"@
    try {
        $evaluation=Invoke-PersistentBrowserHarnessEvaluation $Resource $expression
        $targetCount=[int]$evaluation.targetCount
        if($targetCount -eq 0){
            return [pscustomobject]@{
                standing='FIRST_PARTY_OBSERVER_UNAVAILABLE';detail='persistent Browser Harness daemon has no exact ChatGPT conversation target'
                assistantOutput=$null;conversationId=$conversationId;userMessageId=$null;assistantMessageId=$null;requestId=$null;turnTraceId=$null
            }
        }
        if($targetCount -ne 1){
            return [pscustomobject]@{
                standing='AMBIGUOUS_CARRIER';detail='persistent Browser Harness daemon has multiple exact ChatGPT conversation targets'
                assistantOutput=$null;conversationId=$conversationId;userMessageId=$null;assistantMessageId=$null;requestId=$null;turnTraceId=$null
            }
        }
        if($evaluation.exceptionDetails -eq $true -or $null -eq $evaluation.value){
            throw 'persistent Browser Harness Runtime.evaluate returned no value'
        }
        return $evaluation.value
    } catch {
        return [pscustomobject]@{
            standing='FIRST_PARTY_OBSERVER_UNAVAILABLE';detail='persistent Browser Harness observer evaluation failed'
            assistantOutput=$null;conversationId=$conversationId;userMessageId=$null;assistantMessageId=$null;requestId=$null;turnTraceId=$null
        }
    }
}

function Close-ExactBrowserWindow([object]$Browser) {
    $root=Get-Root $Browser
    $pattern=$root.GetCurrentPattern([System.Windows.Automation.WindowPattern]::Pattern)
    $pattern.Close()
}

if($Mode -eq 'session-export'){
    Export-PrivateChatSession $ChromePath $SessionBundlePath $StageRoot
    exit 0
}

if($Mode -eq 'observe' -or $Mode -eq 'release'){
    if([string]::IsNullOrWhiteSpace($EffectId) -or [string]::IsNullOrWhiteSpace($TargetResource)){
        throw 'EffectId and TargetResource are required for observe/release'
    }

if(-not (Test-Path -LiteralPath $ChromePath -PathType Leaf)){
        if($Mode -eq 'observe'){Emit-OutputObservation 'CARRIER_UNAVAILABLE' $null 'normal Chrome executable unavailable' $null}
        else{Emit-ReleaseReceipt 'CARRIER_UNAVAILABLE' $null 'normal Chrome executable unavailable'}
        exit 0
    }
    $windows=@(Get-Process chrome -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0})
    if($windows.Count -eq 0){
        if($Mode -eq 'release'){Emit-ReleaseReceipt 'ALREADY_RELEASED' $null 'no normal Chrome main window remains'}
        else{Emit-OutputObservation 'CARRIER_UNAVAILABLE' $null 'no normal Chrome main window is available' $null}
        exit 0
    }
    $matches=@(Find-BrowserForResource $TargetResource)
    if($matches.Count -eq 0){
        if($Mode -eq 'release'){Emit-ReleaseReceipt 'TARGET_RESOURCE_MISMATCH' $null 'no visible Chrome carrier is bound to the expected provider resource'}
        else{Emit-OutputObservation 'TARGET_RESOURCE_MISMATCH' $null 'no visible Chrome carrier is bound to the expected provider resource' $null}
        exit 0
    }
    if($matches.Count -ne 1){
        if($Mode -eq 'release'){Emit-ReleaseReceipt 'AMBIGUOUS_CARRIER' $null 'multiple Chrome carriers are bound to the expected provider resource'}
        else{Emit-OutputObservation 'AMBIGUOUS_CARRIER' $null 'multiple Chrome carriers are bound to the expected provider resource' $null}
        exit 0
    }
    $browser=$matches[0]
    $root=Get-Root $browser
    $observedResource=$TargetResource
    if($Mode -eq 'observe'){
        if([string]::IsNullOrWhiteSpace($PromptDigest)){throw 'PromptDigest is required for observe'}
        $deadline=(Get-Date).AddSeconds(180)
        $observation=$null
        while((Get-Date) -lt $deadline){
            $observation=Get-FirstPartyTurnObservation $observedResource $EffectId
            if([string]$observation.standing -eq 'CAPTURED'){break}
            if([string]$observation.standing -notin @('EXPECTED_USER_TURN_NOT_VISIBLE','ASSISTANT_OUTPUT_NOT_COMPLETE')){
                break
            }
            Start-Sleep -Milliseconds 750
        }
        if($null -eq $observation){
            Emit-OutputObservation 'FIRST_PARTY_OBSERVER_UNAVAILABLE' $observedResource 'first-party turn observer returned no evidence' $null
            exit 0
        }
        $standing=[string]$observation.standing
        if($standing -eq 'CAPTURED'){
            Emit-OutputObservation 'CAPTURED' $observedResource ([string]$observation.detail) ([string]$observation.assistantOutput) $observation
            exit 0
        }
        if($standing -notin @(
            'FIRST_PARTY_OBSERVER_UNAVAILABLE','AMBIGUOUS_CARRIER','TARGET_RESOURCE_MISMATCH',
            'EXPECTED_USER_TURN_NOT_VISIBLE','EXPECTED_USER_TURN_AMBIGUOUS',
            'ASSISTANT_OUTPUT_NOT_COMPLETE','ASSISTANT_OUTPUT_EMPTY'
        )){$standing='FIRST_PARTY_OBSERVER_UNAVAILABLE'}
        Emit-OutputObservation $standing $observedResource ([string]$observation.detail) $null $observation
        exit 0
    }
    $releaseObservation=Get-FirstPartyTurnObservation $observedResource $EffectId
    if([string]$releaseObservation.standing -ne 'CAPTURED'){
        Emit-ReleaseReceipt 'OUTPUT_NOT_COMPLETE' $observedResource ('refusing carrier release before first-party assistant turn completes: '+[string]$releaseObservation.standing)
        exit 0
    }
    try {
        Close-ExactBrowserWindow $browser
    } catch {
        Emit-ReleaseReceipt 'RELEASE_INCOMPLETE' $observedResource 'exact target Chrome window could not be closed without process takeover'
        exit 0
    }
    $deadline=(Get-Date).AddSeconds(8)
    while((Get-Date) -lt $deadline){
        $remaining=@(Find-BrowserForResource $TargetResource)
        if($remaining.Count -eq 0){break}
        Start-Sleep -Milliseconds 250
    }
    $remaining=@(Find-BrowserForResource $TargetResource)
    if($remaining.Count -eq 0){Emit-ReleaseReceipt 'RELEASED' $observedResource 'exact target conversation window released without terminating shared Chrome processes'}
    else{Emit-ReleaseReceipt 'RELEASE_INCOMPLETE' $observedResource 'exact target conversation window remains after targeted close'}
    exit 0
}

if(-not (Test-Path -LiteralPath $ChromePath -PathType Leaf)){
    if($Mode -eq 'classify'){
        Emit-Classification 'UNKNOWN' 'normal Chrome executable unavailable'
    } else {
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:chrome-unavailable' $false 'chrome-unavailable'
    }
    exit 0
}
if($Mode -notin @('classify','session-export') -and ([string]::IsNullOrWhiteSpace($EffectId) -or [string]::IsNullOrWhiteSpace($RequestDigest))){
    throw 'EffectId and RequestDigest are required outside classify mode'
}
if($Mode -eq 'classify'){
    $existing=@(Get-Process chrome -ErrorAction SilentlyContinue)
    if($existing.Count -gt 0 -and $ExistingBrowserPolicy -eq 'refuse'){
        Emit-Classification 'BUSY' 'normal Chrome already running and host policy refuses shared-profile carrier windows'
        exit 0
    }
    if($existing.Count -gt 0 -and $ExistingBrowserPolicy -eq 'new-window' -and -not (Test-ExistingChromeNetworkFence $ProxyUrl)){
        Emit-Classification 'BUSY' 'existing Chrome network fence unverified'
        exit 0
    }
    try {
        $args=@('--new-window','--force-renderer-accessibility','--disable-session-crashed-bubble','--no-first-run','--disable-quic',('--proxy-server='+$ProxyUrl),'--proxy-bypass-list=<-loopback>','--force-webrtc-ip-handling-policy=disable_non_proxied_udp','about:blank')
        Start-Process -FilePath $ChromePath -ArgumentList $args | Out-Null
        $deadline=(Get-Date).AddSeconds(12)
        $browser=$null
        while((Get-Date) -lt $deadline){
            $browser=@(Get-Process chrome -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0} | Sort-Object StartTime -Descending | Select-Object -First 1)
            if($browser.Count -eq 1){break}
            Start-Sleep -Milliseconds 250
        }
        if($null -eq $browser -or $browser.Count -ne 1){ Emit-Classification 'UNKNOWN' 'normal Chrome window unavailable'; exit 0 }
        $browser=$browser[0]
        $root=Get-Root $browser
        $address=Get-EditById $root 'view_1012'
        if($null -eq $address){ Emit-Classification 'UNKNOWN' 'normal Chrome address bar unavailable'; exit 0 }
        $address.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue('https://chatgpt.com/')
        $address.SetFocus()
        Start-Sleep -Milliseconds 700
        $choice=Get-CanonicalChatGptRootNavigationChoice $root
        if($null -eq $choice){ Emit-Classification 'UNKNOWN' 'canonical ChatGPT root navigation choice unavailable or ambiguous'; exit 0 }
        $choice.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
        $page=Wait-ForChatGptPage $browser 75
        if($page.Standing -eq 'READY'){
            $readyAddress=Get-AddressValue $page.Root
            if(-not (Test-CanonicalChatGptComposeAddress $readyAddress)){
                Emit-Classification 'UNKNOWN' 'temporary or non-durable ChatGPT compose route observed before effect'
                exit 0
            }
            Emit-Classification 'READY' $page.Detail
            exit 0
        }
        if($page.Standing -eq 'CHALLENGE_GATED'){Emit-Classification 'CHALLENGE_GATED' $page.Detail;exit 0}
        if($page.Standing -eq 'AUTH_REQUIRED'){Emit-Classification 'AUTH_REQUIRED' $page.Detail;exit 0}
        if($page.Standing -eq 'NETWORK_UNAVAILABLE'){Emit-Classification 'UNKNOWN' $page.Detail;exit 0}
        Emit-Classification 'UNKNOWN' $page.Detail
    } catch {
        $detail=('classification '+$_.Exception.GetType().Name+': '+$_.Exception.Message)
        if($detail.Length -gt 800){$detail=$detail.Substring(0,800)}
        Emit-Classification 'UNKNOWN' $detail
    }
    exit 0
}

if(-not $PromptPath -or -not (Test-Path -LiteralPath $PromptPath -PathType Leaf)){
    Emit-Receipt 'pre-effect-failed' $null 'user-browser:prompt-unavailable' $false 'prompt-unavailable'
    exit 0
}
$observedPrompt='sha256:' + (Get-FileHash -LiteralPath $PromptPath -Algorithm SHA256).Hash.ToLowerInvariant()
if(-not $PromptDigest -or $observedPrompt -ne $PromptDigest){
    Emit-Receipt 'pre-effect-failed' $null 'user-browser:prompt-digest-mismatch' $false 'prompt-digest-mismatch'
    exit 0
}
$attachment=$null
if($AttachmentManifestPath -or $AttachmentManifestDigest -or $StageRoot){
    if(-not $AttachmentManifestPath -or -not $AttachmentManifestDigest -or -not $StageRoot -or -not (Test-Path -LiteralPath $AttachmentManifestPath -PathType Leaf)){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-manifest-unavailable' $false 'attachment-manifest-unavailable'
        exit 0
    }
    $observedManifest='sha256:' + (Get-FileHash -LiteralPath $AttachmentManifestPath -Algorithm SHA256).Hash.ToLowerInvariant()
    if($observedManifest -ne $AttachmentManifestDigest){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-manifest-digest-mismatch' $false 'attachment-manifest-digest-mismatch'
        exit 0
    }
    try{$manifest=Get-Content -LiteralPath $AttachmentManifestPath -Raw -Encoding UTF8 | ConvertFrom-Json}catch{
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-manifest-invalid' $false 'attachment-manifest-invalid'; exit 0
    }
    $manifestAttachments=@($manifest.attachments)
    if($manifest.schemaVersion -ne 1 -or $manifest.kind -ne 'ordivon.user-browser-attachment-manifest' -or $manifestAttachments.Count -lt 1 -or $manifestAttachments.Count -gt 4){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-manifest-unsupported' $false 'attachment-manifest-unsupported'
        exit 0
    }
    $attachments=New-Object System.Collections.Generic.List[object]
    $rootFull=[IO.Path]::GetFullPath($StageRoot).TrimEnd('\')
    foreach($attachment in $manifestAttachments){
        $relative=[string]$attachment.stagingRelativePath
        if([string]::IsNullOrWhiteSpace($relative) -or [IO.Path]::IsPathRooted($relative) -or $relative -match '(^|/)\.\.(/|$)' -or $relative.Contains('\')){
            Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-relative-path-invalid' $false 'attachment-relative-path-invalid'
            exit 0
        }
        $attachmentPath=[IO.Path]::GetFullPath((Join-Path $rootFull ($relative -replace '/','\')))
        if(-not $attachmentPath.StartsWith($rootFull+'\',[StringComparison]::OrdinalIgnoreCase) -or -not (Test-Path -LiteralPath $attachmentPath -PathType Leaf)){
            Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-path-unavailable' $false 'attachment-path-unavailable'
            exit 0
        }
        $observedAttachment='sha256:' + (Get-FileHash -LiteralPath $attachmentPath -Algorithm SHA256).Hash.ToLowerInvariant()
        if($observedAttachment -ne [string]$attachment.digest){
            Emit-Receipt 'pre-effect-failed' $null 'user-browser:attachment-digest-mismatch' $false 'attachment-digest-mismatch'
            exit 0
        }
        $attachment | Add-Member -NotePropertyName resolvedPath -NotePropertyValue $attachmentPath -Force
        $attachments.Add($attachment)
    }
}
if($Mode -eq 'reconcile'){
    Emit-Receipt 'unknown' $null 'user-browser:reconcile-has-no-exact-provider-binding-evidence; resend-forbidden' $true 'reconcile-no-binding'
    exit 0
}

$existing=@(Get-Process chrome -ErrorAction SilentlyContinue)
if($existing.Count -gt 0 -and $ExistingBrowserPolicy -eq 'refuse'){
    Emit-Receipt 'pre-effect-failed' $null 'user-browser:chrome-already-running; host-policy-refuses-shared-profile-window' $false 'chrome-busy'
    exit 0
}
if($existing.Count -gt 0 -and $ExistingBrowserPolicy -eq 'new-window' -and -not (Test-ExistingChromeNetworkFence $ProxyUrl)){
    Emit-Receipt 'pre-effect-failed' $null 'user-browser:existing-chrome-network-fence-unverified' $false 'network-fence'
    exit 0
}

$providerEffectAttempted=$false
try {
    $args=@(
        '--new-window',
        '--force-renderer-accessibility',
        '--disable-session-crashed-bubble',
        '--no-first-run',
        '--disable-quic',
        ('--proxy-server='+$ProxyUrl),
        '--proxy-bypass-list=<-loopback>',
        '--force-webrtc-ip-handling-policy=disable_non_proxied_udp',
        'about:blank'
    )
    Start-Process -FilePath $ChromePath -ArgumentList $args | Out-Null
    $deadline=(Get-Date).AddSeconds(12)
    $browser=$null
    while((Get-Date) -lt $deadline){
        $browser=@(Get-Process chrome -ErrorAction SilentlyContinue | Where-Object {$_.MainWindowHandle -ne 0} | Sort-Object StartTime -Descending | Select-Object -First 1)
        if($browser.Count -eq 1){break}
        Start-Sleep -Milliseconds 250
    }
    if($null -eq $browser -or $browser.Count -ne 1){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:chrome-window-unavailable' $false 'window-unavailable'
        exit 0
    }
    $browser=$browser[0]
    $root=Get-Root $browser
    $address=Get-EditById $root 'view_1012'
    if($null -eq $address){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:address-bar-unavailable' $false 'address-unavailable'
        exit 0
    }
    $address.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern).SetValue('https://chatgpt.com/')
    $address.SetFocus()
    Start-Sleep -Milliseconds 700
    $choice=Get-CanonicalChatGptRootNavigationChoice $root
    if($null -eq $choice){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:canonical-chatgpt-root-navigation-choice-unavailable-or-ambiguous' $false 'nav-choice-unavailable'
        exit 0
    }
    $choice.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    $page=Wait-ForChatGptPage $browser 75
    $root=$page.Root
    $composer=$page.Composer
    if($page.Standing -eq 'CHALLENGE_GATED'){
        Emit-Receipt 'pre-effect-failed' $null 'provider-boundary:CHALLENGE_GATED' $false 'challenge-gated';exit 0
    }
    if($page.Standing -eq 'AUTH_REQUIRED'){
        Emit-Receipt 'human-required' $null 'provider-boundary:AUTH_REQUIRED' $false 'auth-required';exit 0
    }
    if($page.Standing -eq 'NETWORK_UNAVAILABLE'){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:provider-network-unavailable' $false 'provider-network-unavailable';exit 0
    }
    if($page.Standing -ne 'READY' -or $null -eq $composer){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:composer-readiness-timeout' $false 'composer-readiness-timeout';exit 0
    }
    $composeAddress=Get-AddressValue $root
    if(-not (Test-CanonicalChatGptComposeAddress $composeAddress)){
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:temporary-or-nondurable-compose-route-before-effect' $false 'noncanonical-compose-route';exit 0
    }
    $observerGate=Ensure-FirstPartyTurnObserverReadyBeforeSend
    if([string]$observerGate.Standing -eq 'HUMAN_APPROVAL_REQUIRED'){
        Emit-Receipt 'human-required' $null 'browser-control:HUMAN_REMOTE_DEBUGGING_REQUIRED' $false 'first-party-observer-human-approval-required'
        exit 0
    }
    if([string]$observerGate.Standing -ne 'READY'){
        Emit-Receipt 'pre-effect-failed' $null ('user-browser:first-party-turn-observer-unavailable-before-send; '+[string]$observerGate.Detail) $false 'first-party-observer-unavailable'
        exit 0
    }
    if($null -ne $attachments){
        foreach($attachment in $attachments){
            Upload-ExactAttachment $browser $root ([string]$attachment.resolvedPath) ([string]$attachment.presentationName)
            $root=Get-Root $browser
            $composer=Get-Composer $root
            if($null -eq $composer){throw 'composer unavailable after attachment upload'}
        }
    }
    $prompt=[IO.File]::ReadAllText($PromptPath,[Text.Encoding]::UTF8)
    $composer=Set-ComposerTextFresh $browser $prompt 'composer prompt'
    Start-Sleep -Milliseconds 700
    $root=Get-Root $browser
    $composer=Get-Composer $root
    if($null -eq $composer){
        $null=Set-ComposerTextFresh $browser $prompt 'composer refresh before send'
        $root=Get-Root $browser
        $composer=Get-Composer $root
    }
    $preSendAddress=Get-AddressValue $root
    if(-not (Test-CanonicalChatGptComposeAddress $preSendAddress)){
        try{$null=Set-ComposerTextFresh $browser '' 'composer clear after noncanonical route'}catch{}
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:temporary-or-nondurable-compose-route-before-send' $false 'noncanonical-compose-route'
        exit 0
    }
    $send=Get-SendControl $root $composer
    if($null -eq $send){
        $null=Set-ComposerTextFresh $browser '' 'composer clear'
        Emit-Receipt 'pre-effect-failed' $null 'user-browser:send-control-unavailable' $false 'send-unavailable'
        exit 0
    }
    $providerEffectAttempted=$true
    $send.GetCurrentPattern([System.Windows.Automation.InvokePattern]::Pattern).Invoke()
    $resource=$null
    $composerCleared=$false
    $deadline=(Get-Date).AddSeconds(90)
    while((Get-Date) -lt $deadline){
        Start-Sleep -Milliseconds 500
        $root=Get-Root $browser
        $url=Get-AddressValue $root
        $resource=Get-CanonicalChatResource $url
        $current=Get-Composer $root
        if($null -ne $current){
            try {
                $v=$current.GetCurrentPattern([System.Windows.Automation.ValuePattern]::Pattern)
                if([string]::IsNullOrEmpty([string]$v.Current.Value)){$composerCleared=$true}
            } catch {}
        }
        if($resource){break}
    }
    if($resource){
        $turnDeadline=(Get-Date).AddSeconds(30)
        $turnObservation=$null
        while((Get-Date) -lt $turnDeadline){
            $turnObservation=Get-FirstPartyTurnObservation $resource $EffectId
            if([string]$turnObservation.standing -in @('CAPTURED','ASSISTANT_OUTPUT_NOT_COMPLETE','ASSISTANT_OUTPUT_EMPTY')){break}
            if([string]$turnObservation.standing -notin @('EXPECTED_USER_TURN_NOT_VISIBLE')){break}
            Start-Sleep -Milliseconds 500
        }
        if($null -ne $turnObservation -and [string]$turnObservation.standing -in @('CAPTURED','ASSISTANT_OUTPUT_NOT_COMPLETE','ASSISTANT_OUTPUT_EMPTY')){
            Emit-Receipt 'bound' $resource 'first-party conversation data observed exact effect user turn' $true (
                $resource+'|'+[string]$turnObservation.userMessageId
            )
        } else {
            Emit-Receipt 'unknown' $null 'normal Chrome SEND crossed but first-party turn binding was not proven' $true 'first-party-binding-unknown'
        }
    } elseif($composerCleared){
        Emit-Receipt 'submit-observed' $null 'normal Chrome submit observed without stable provider coordinate' $true 'composer-cleared'
    } else {
        Emit-Receipt 'unknown' $null 'normal Chrome effect outcome ambiguous after SEND boundary' $true 'post-send-ambiguous'
    }
} catch {
    $detail=('user-browser:'+($_.Exception.GetType().Name)+': '+$_.Exception.Message)
    if($detail.Length -gt 800){$detail=$detail.Substring(0,800)}
    if($providerEffectAttempted){
        Emit-Receipt 'unknown' $null $detail $true 'exception-after-send'
    } else {
        Emit-Receipt 'pre-effect-failed' $null $detail $false 'exception-before-send'
    }
}
exit 0
