"""Windows Runtime active-user, ACL, and owner tool consumption contract."""
import os
import subprocess
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "windows" / "workspace_environment_doctor.ps1"


def test_windows_runtime_agent_doctor_uses_native_cwd_and_refuses_service_identity():
    text = SCRIPT.read_text(encoding="utf-8")
    assert "[IO.Directory]::GetCurrentDirectory()" in text
    assert "SERVICE_IDENTITY_NOT_AGENT" in text
    assert "WORKSPACE_ACCESS_DENIED" in text
    assert "Set-Location -LiteralPath $physicalCwd" in text
    assert "OWNER_MANIFEST_MISSING" in text
    assert "OWNER_TOOL_UNAVAILABLE" in text
    assert "mise" in text
    assert "WindowsApps" in text
    assert "Get-Command" in text
    assert "ConvertTo-Json" in text
    assert "$ownerSearchBoundary" in text
    assert "WORKSPACE_GIT_UNAVAILABLE" in text
    assert "Set-Acl" not in text
    assert "icacls" not in text
    assert "Invoke-WebRequest" not in text



def test_windows_doctor_verifies_checkout_identity_before_scoped_mise_trust():
    code = SCRIPT.read_text(encoding="utf-8")
    # A Git bundle checkout belongs to the active user but is not auto-trusted.
    # Only an exact source revision makes a process-local trust exception safe.
    assert "WORKSPACE_REVISION_MISMATCH" in code
    assert "gitRoot" in code
    assert "MISE_TRUSTED_CONFIG_PATHS" in code
    assert "MISE_AUTO_INSTALL" in code
    assert "'false'" in code
    assert code.index("WORKSPACE_REVISION_MISMATCH") < code.index("MISE_TRUSTED_CONFIG_PATHS")
    assert code.index("MISE_TRUSTED_CONFIG_PATHS") < code.index("which $tool")



def test_windows_doctor_returns_exact_owner_tool_paths_for_agent_consumers():
    code = SCRIPT.read_text(encoding="utf-8")
    # A shim in the inherited PATH is not proof of which mise-pinned tool
    # an Agent should execute. The READY receipt includes concrete paths.
    assert "$selectedToolPaths = [ordered]@{}" in code
    assert "Test-Path -LiteralPath $selectedPath -PathType Leaf" in code
    assert code.index("OWNER_MANIFEST_MISSING") < code.index("$selectedToolPaths[$tool]")


def test_user_owned_standalone_clone_is_opt_in_and_git_digest_bound():
    source = SCRIPT.read_text(encoding="utf-8")
    assert "STANDALONE_CHECKOUT_REQUIRED" in source
    assert "objects\\info\\alternates" in source
    assert "status --porcelain" in source
    assert "HEAD:mise.toml" in source
    assert "hash-object mise.toml" in source
    assert "safe.directory=*" not in source


def test_native_parameter_and_tool_receipt_contract():
    # Parse the actual source without executing the Windows doctor.
    command = r"""
$tokens = $null
$errors = $null
$ast = [System.Management.Automation.Language.Parser]::ParseFile(
    $env:ORDIVON_PS_SOURCE, [ref]$tokens, [ref]$errors)
$ErrorActionPreference = 'Stop'
function Require($condition, $message) { if (-not $condition) { throw $message } }
Require ($errors.Count -eq 0) 'parse errors'
$params = @{}
foreach ($p in $ast.ParamBlock.Parameters) { $params[$p.Name.VariablePath.UserPath] = $p }
Require ($params['RequireGit'].StaticType.Name -eq 'SwitchParameter') 'Git switch type'
Require ($params['RequireGit'].DefaultValue -is [System.Management.Automation.Language.VariableExpressionAst] -and
    $params['RequireGit'].DefaultValue.VariablePath.UserPath -eq 'true') 'Git default'
foreach ($name in @('WorkspacePath', 'ExpectedRevision')) {
    $p = $params[$name]
    Require ($p.StaticType -eq [string]) "parameter type: $name"
    Require ($p.DefaultValue -is [System.Management.Automation.Language.StringConstantExpressionAst] -and
        $p.DefaultValue.Value -ceq '') "parameter default: $name"
}
$loops = @($ast.FindAll({param($n)
    $n -is [System.Management.Automation.Language.ForEachStatementAst] -and
        $n.Variable.VariablePath.UserPath -eq 'tool'
}, $true))
Require ($loops.Count -eq 1) 'unique tool loop'
$statements = $loops[0].Body.Statements
$assignments = @($statements | Where-Object {
    $_ -is [System.Management.Automation.Language.AssignmentStatementAst] -and
        $_.Left.Extent.Text -eq '$selected'
})
Require ($assignments.Count -eq 1) 'tool selection assignment'
$selection = $assignments[0]
$commands = @($selection.Right.FindAll({param($n)
    $n -is [System.Management.Automation.Language.CommandAst]
}, $true))
Require ($commands.Count -eq 1) 'single native tool selection command'
$elements = $commands[0].CommandElements
Require ($elements.Count -eq 3 -and $elements[0].Extent.Text -eq '$mise.Source' -and
    $elements[1].Value -eq 'which' -and $elements[2].VariablePath.UserPath -eq 'tool') 'tool selection'
$redirections = @($commands[0].Redirections)
Require ($redirections.Count -eq 1 -and $redirections[0].FromStream.ToString() -eq 'Error' -and
    $redirections[0].Location.VariablePath.UserPath -eq 'null') 'native stderr redirection'
$index = [array]::IndexOf(@($statements), $selection)
$next = $statements[$index + 1]
Require ($next -is [System.Management.Automation.Language.AssignmentStatementAst] -and
    $next.Left.Extent.Text -eq '$selectionExitCode' -and
    $next.Right.Extent.Text -eq '$LASTEXITCODE') 'immediate exit-code capture'
$last = $statements[-1]
Require ($last -is [System.Management.Automation.Language.AssignmentStatementAst] -and
    $last.Left.Extent.Text -eq '$selectedToolPaths[$tool]' -and
    $last.Right.Extent.Text -eq '$selectedPath') 'selected path assignment'
$receipts = @($ast.FindAll({param($n)
    $n -is [System.Management.Automation.Language.HashtableAst] -and
        'selectedToolPaths' -in @($n.KeyValuePairs | ForEach-Object {$_.Item1.Value})
}, $true))
Require ($receipts.Count -eq 1) 'unique selection receipt'
$pipeline = $receipts[0].Parent.Parent.Parent
Require ($pipeline -is [System.Management.Automation.Language.PipelineAst] -and
    $pipeline.PipelineElements.Count -eq 2 -and
    $pipeline.PipelineElements[1].GetCommandName() -eq 'ConvertTo-Json') 'JSON receipt output'
$fields = @{}
foreach ($pair in $receipts[0].KeyValuePairs) { $fields[$pair.Item1.Value] = $pair.Item2 }
Require ($fields['standing'].PipelineElements[0].Expression.Value -ceq 'READY_TO_CONSUME') 'receipt standing'
Require ($fields['selectedToolPaths'].PipelineElements[0].Expression.VariablePath.UserPath -eq
    'selectedToolPaths') 'receipt paths binding'
$nonClaims = @($fields['nonClaims'].FindAll({param($n)
    $n -is [System.Management.Automation.Language.StringConstantExpressionAst]
}, $true) | ForEach-Object {$_.Value})
Require (@('dependencies_materialized', 'task_completed', 'external_effects' |
    Where-Object {$_ -notin $nonClaims}).Count -eq 0) 'receipt non-claims'
"""
    subprocess.run(
        ["pwsh", "-NoProfile", "-NonInteractive", "-Command", command],
        check=True,
        capture_output=True,
        text=True,
        env={**os.environ, "ORDIVON_PS_SOURCE": str(SCRIPT)},
        timeout=25,
    )
