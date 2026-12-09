use super::*;

#[test]
fn explicit_root_workspace_identity_is_not_forbidden_by_policy() {
    let sandbox = Sandbox::new("explicit-root-workspace-owner");
    let mut config = sandbox.config();
    config.workspace_uid = Some(0);
    config.workspace_gid = Some(0);
    config.validate().unwrap();
}

#[test]
fn public_requests_reject_unknown_fields_and_path_escape() {
    let forged = serde_json::json!({
        "schemaVersion": 1,
        "workspaceId": "workspace-1",
        "relativePath": "README.md",
        "maxBytes": 1024,
        "command": "rm -rf /"
    });
    assert!(serde_json::from_value::<WorkspaceReadRequest>(forged).is_err());

    let request = WorkspaceReadRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-1".to_string(),
        relative_path: "../outside".to_string(),
        max_bytes: 1024,
    };
    assert_eq!(
        request.validate_shape().unwrap_err().code,
        UniversalExecErrorCode::WorkspacePathDenied
    );
}

#[test]
fn workspace_open_missing_revision_is_classified_before_creation() {
    let sandbox = Sandbox::new("workspace-missing-revision");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-missing-revision";

    let error = create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "definitely-missing-revision".to_string(),
        },
    )
    .unwrap_err();

    assert_eq!(error.code, UniversalExecErrorCode::RevisionNotFound);
    assert_eq!(error.field.as_deref(), Some("sourceRevision"));
    assert!(!config.workspace_path(workspace_id).exists());
    assert!(!config.workspace_record_path(workspace_id).exists());
}

#[test]
fn abandoned_git_worktree_without_workspace_identity_is_not_a_normal_duplicate() {
    let sandbox = Sandbox::new("workspace-open-interrupted-after-git");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let workspace_id = "workspace-open-interrupted";
    let target = config.workspace_path(workspace_id);
    let record = config.workspace_record_path(workspace_id);

    // This is the real Git side effect performed by
    // create_git_workspace_record BEFORE write_json_atomic(record).
    run_git(
        &source,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    assert!(target.is_dir());
    assert!(!record.exists());

    let open = create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap_err();
    assert_eq!(open.code, UniversalExecErrorCode::MetadataCorrupt);
    assert_eq!(open.field.as_deref(), Some("workspaceId"));
    assert!(
        !open.retryable,
        "do not blindly reissue a physical Git effect"
    );

    let get = load_workspace_record(&config, workspace_id).unwrap_err();
    assert_eq!(get.code, UniversalExecErrorCode::MetadataCorrupt);

    let inventory = list_open_workspace_record_inventory(&config).unwrap();
    let issue = inventory
        .issues
        .iter()
        .find(|issue| issue.workspace_id == workspace_id)
        .expect("physical worktree without an identity record must be surfaced");
    assert_eq!(issue.error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert!(inventory
        .records
        .iter()
        .all(|record| record.workspace_id != workspace_id));

    let close = remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            force: false,
            consumer_released: false,
            expected_source_state_digest: None,
        },
    )
    .unwrap_err();
    assert_eq!(close.code, UniversalExecErrorCode::MetadataCorrupt);
    assert!(
        target.exists(),
        "no automatic adoption or destructive cleanup"
    );
    run_git(
        &source,
        ["worktree", "remove", "--force", target.to_str().unwrap()],
    );
}

#[test]
fn interrupted_open_reuses_durable_intent_and_real_git_without_second_add() {
    let sandbox = Sandbox::new("workspace-open-physical-replay");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let workspace_id = "workspace-opening-reconcile";
    let target = config.workspace_path(workspace_id);
    let record = config.workspace_record_path(workspace_id);
    let revision = std::process::Command::new("git")
        .arg("-C")
        .arg(&source)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert!(revision.status.success());
    let commit = String::from_utf8(revision.stdout)
        .unwrap()
        .trim()
        .to_owned();
    let request = GitWorkspaceCreateRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: workspace_id.to_string(),
        source_repo: source.to_string_lossy().into_owned(),
        source_revision: commit.clone(),
    };
    write_json_atomic(
        &record,
        &serde_json::json!({
            "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
            "state": "opening",
            "sourceRepo": source.to_string_lossy(),
            "sourceRevision": commit,
            "requestedRevision": commit,
            "createdUnixMs": 54321
        }),
    )
    .unwrap();
    // An opening intent is a valid intermediate state, not corrupt metadata.
    let pending = load_workspace_record(&config, workspace_id).unwrap_err();
    assert_eq!(pending.code, UniversalExecErrorCode::WorkspaceStateMismatch);
    assert!(pending.retryable);
    // A malformed record that merely claims "opening" must remain corruption.
    let original = fs::read(&record).unwrap();
    write_json_atomic(&record, &serde_json::json!({"state": "opening"})).unwrap();
    let malformed = load_workspace_record(&config, workspace_id).unwrap_err();
    assert_eq!(malformed.code, UniversalExecErrorCode::MetadataCorrupt);
    assert!(!malformed.retryable);
    fs::write(&record, original).unwrap();
    // An actual Git worktree add happened before this process disappeared.
    run_git(
        &source,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    let before = fs::read(target.join(".git")).unwrap();
    // The physical inventory is the actual workspace.list consumer seam.
    // An interrupted OPENING is visible as a pending issue, never as OPEN.
    let inventory = list_open_workspace_record_inventory(&config).unwrap();
    assert!(inventory.records.is_empty());
    assert_eq!(inventory.issues.len(), 1);
    assert_eq!(inventory.issues[0].workspace_id, workspace_id);
    assert_eq!(
        inventory.issues[0].error.code,
        UniversalExecErrorCode::WorkspaceStateMismatch
    );
    assert!(inventory.issues[0].error.retryable);
    let opened = create_git_workspace(&config, &request).unwrap();
    let inventory = list_open_workspace_record_inventory(&config).unwrap();
    assert!(inventory.issues.is_empty());
    assert_eq!(inventory.records.len(), 1);
    assert_eq!(inventory.records[0].workspace_id, workspace_id);
    assert_eq!(opened.source_revision, commit);
    assert_eq!(fs::read(target.join(".git")).unwrap(), before);
    let recovered = load_workspace_record(&config, workspace_id).unwrap();
    assert_eq!(recovered.created_unix_ms, 54321);
    assert_eq!(recovered.source_revision, commit);
    let duplicate = create_git_workspace(&config, &request).unwrap_err();
    assert_eq!(duplicate.code, UniversalExecErrorCode::WorkspaceExists);
}

#[test]
fn interrupted_open_dependency_scope_is_not_global() {
    let sandbox = Sandbox::new("workspace-opening-dependency-scope");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let parent_id = "workspace-opening-parent";
    let peer_id = "workspace-opening-peer";
    let parent = create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: parent_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let commit = git_text(&source, ["rev-parse", "HEAD"]);
    let record = config.workspace_record_path(peer_id);
    let mut intent = serde_json::json!({
        "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
        "state": "opening",
        "sourceRepo": source.to_string_lossy(),
        "sourceRevision": commit,
        "requestedRevision": commit,
        "createdUnixMs": 99
    });
    write_json_atomic(&record, &intent).unwrap();
    assert!(workspace_cleanup_dependents(&config, parent_id)
        .unwrap()
        .is_empty());
    let target = config.workspace_path(peer_id);
    run_git(
        &source,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    assert!(workspace_cleanup_dependents(&config, parent_id)
        .unwrap()
        .is_empty());
    let unique = target.join("unshipped.txt");
    fs::write(&unique, b"unique unshipped content").unwrap();
    assert!(workspace_cleanup_dependents(&config, parent_id).is_err());
    assert_eq!(fs::read(&unique).unwrap(), b"unique unshipped content");
    fs::remove_file(unique).unwrap();
    run_git(&source, ["worktree", "remove", target.to_str().unwrap()]);
    // A real independent Git source inside the parent remains a dependency.
    let nested = config
        .workspace_path(&parent.workspace_id)
        .join("nested-source");
    fs::create_dir_all(&nested).unwrap();
    init_git_repo(&nested);
    let nested_commit = git_text(&nested, ["rev-parse", "HEAD"]);
    intent["sourceRepo"] = serde_json::json!(nested.to_string_lossy());
    intent["sourceRevision"] = serde_json::json!(nested_commit);
    intent["requestedRevision"] = serde_json::json!(nested_commit);
    write_json_atomic(&record, &intent).unwrap();
    assert_eq!(
        workspace_cleanup_dependents(&config, parent_id).unwrap(),
        vec![peer_id.to_string()]
    );
    // Missing source authority is UNKNOWN and must block closure.
    intent["sourceRepo"] = serde_json::json!(sandbox.root.join("missing-source").to_string_lossy());
    write_json_atomic(&record, &intent).unwrap();
    assert!(workspace_cleanup_dependents(&config, parent_id).is_err());
}

#[test]
fn interrupted_open_intent_without_git_effect_can_finish_on_same_request() {
    let sandbox = Sandbox::new("workspace-open-intent-only");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let id = "workspace-open-intent-only";
    let commit = std::process::Command::new("git")
        .arg("-C")
        .arg(&source)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    let commit = String::from_utf8(commit.stdout).unwrap().trim().to_string();
    write_json_atomic(
        &config.workspace_record_path(id),
        &serde_json::json!({
            "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
            "state": "opening",
            "sourceRepo": source.to_string_lossy(),
            "sourceRevision": commit,
            "requestedRevision": commit,
            "createdUnixMs": 99
        }),
    )
    .unwrap();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: commit.clone(),
        },
    )
    .unwrap();
    assert!(config.workspace_path(id).is_dir());
    assert_eq!(
        load_workspace_record(&config, id).unwrap().created_unix_ms,
        99
    );
}

#[test]
fn interrupted_open_wrong_source_or_dirty_git_is_not_adopted() {
    let sandbox = Sandbox::new("workspace-open-reject-untrusted");
    let source = sandbox.root.join("source");
    let foreign = sandbox.root.join("foreign");
    init_git_repo(&source);
    init_git_repo(&foreign);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let id = "workspace-open-reject-untrusted";
    let target = config.workspace_path(id);
    let commit = std::process::Command::new("git")
        .arg("-C")
        .arg(&source)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    let commit = String::from_utf8(commit.stdout).unwrap().trim().to_string();
    write_json_atomic(
        &config.workspace_record_path(id),
        &serde_json::json!({
            "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
            "state": "opening",
            "sourceRepo": source.to_string_lossy(),
            "sourceRevision": commit,
            "requestedRevision": commit,
            "createdUnixMs": 123
        }),
    )
    .unwrap();
    run_git(
        &foreign,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    let request = GitWorkspaceCreateRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: id.to_string(),
        source_repo: source.to_string_lossy().into_owned(),
        source_revision: commit.clone(),
    };
    let error = create_git_workspace(&config, &request).unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert!(target.exists());
    assert!(config.workspace_record_path(id).exists());
    run_git(
        &foreign,
        ["worktree", "remove", "--force", target.to_str().unwrap()],
    );
    run_git(
        &source,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    fs::write(target.join("unexpected-untracked.txt"), b"unowned data").unwrap();
    let error = create_git_workspace(&config, &request).unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert!(target.join("unexpected-untracked.txt").exists());
    // An altered request cannot reuse even a valid pre-recorded opening.
    let mut other_request = request;
    other_request.source_revision = "a different branch".to_string();
    let error = create_git_workspace(&config, &other_request).unwrap_err();
    assert!(matches!(
        error.code,
        UniversalExecErrorCode::RevisionNotFound | UniversalExecErrorCode::MetadataCorrupt
    ));
    assert!(target.is_dir());
}

#[test]
fn interrupted_open_retains_original_head_even_after_source_branch_moves() {
    let sandbox = Sandbox::new("workspace-open-head-moved");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    config.ensure_store().unwrap();
    let id = "workspace-open-head-moved";
    let old_head = std::process::Command::new("git")
        .arg("-C")
        .arg(&source)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    let old_head = String::from_utf8(old_head.stdout)
        .unwrap()
        .trim()
        .to_string();
    write_json_atomic(
        &config.workspace_record_path(id),
        &serde_json::json!({
            "schemaVersion": UNIVERSAL_EXEC_SCHEMA_VERSION,
            "state": "opening",
            "sourceRepo": source.to_string_lossy(),
            "sourceRevision": old_head,
            "requestedRevision": "HEAD",
            "createdUnixMs": 41
        }),
    )
    .unwrap();
    let target = config.workspace_path(id);
    run_git(
        &source,
        [
            "worktree",
            "add",
            "--detach",
            target.to_str().unwrap(),
            "HEAD",
        ],
    );
    // The caller lost the response. The source then advanced before retry.
    fs::write(source.join("next.txt"), b"new source generation").unwrap();
    run_git(&source, ["add", "next.txt"]);
    run_git(&source, ["commit", "-qm", "move HEAD"]);
    let new_head = std::process::Command::new("git")
        .arg("-C")
        .arg(&source)
        .args(["rev-parse", "HEAD"])
        .output()
        .unwrap();
    assert_ne!(old_head, String::from_utf8(new_head.stdout).unwrap().trim());
    let recovered = create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    assert_eq!(recovered.source_revision, old_head);
    assert_eq!(
        load_workspace_record(&config, id).unwrap().source_revision,
        old_head
    );
}

#[test]
fn workspace_open_non_git_source_is_not_misclassified_as_revision() {
    let sandbox = Sandbox::new("workspace-non-git-source");
    let source = sandbox.root.join("source");
    fs::create_dir_all(&source).unwrap();
    let config = sandbox.config();
    let workspace_id = "workspace-non-git-source";

    let error = create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap_err();

    assert_eq!(error.code, UniversalExecErrorCode::ToolFailed);
    assert_eq!(error.field.as_deref(), Some("sourceRepo"));
    assert!(!config.workspace_path(workspace_id).exists());
    assert!(!config.workspace_record_path(workspace_id).exists());
}

#[test]
fn workspace_round_trip_is_isolated_and_digest_guarded() {
    let sandbox = Sandbox::new("workspace");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-1".to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    let workspace = config.workspace_path("workspace-1");
    assert_ne!(workspace, source);
    let persisted_record: serde_json::Value =
        serde_json::from_slice(&fs::read(config.workspace_record_path("workspace-1")).unwrap())
            .unwrap();
    assert!(
        persisted_record.get("workspacePath").is_none(),
        "new Workspace records must derive path from workspacesRoot/workspaceId"
    );
    assert!(
        persisted_record.get("workspaceId").is_none(),
        "new open Workspace records must bind identity from record filename/request"
    );
    let reloaded = load_workspace_record(&config, "workspace-1").unwrap();
    assert_eq!(
        Path::new(&reloaded.workspace_path),
        canonical_directory(&config.workspace_path("workspace-1"), "workspacePath").unwrap()
    );

    let read = read_workspace_text(
        &config,
        &WorkspaceReadRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-1".to_string(),
            relative_path: "README.md".to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap();
    assert_eq!(read.content, "baseline\n");

    let wrong = WorkspaceWriteRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-1".to_string(),
        relative_path: "README.md".to_string(),
        content: "changed\n".to_string(),
        expected_digest: Some(format!("sha256:{}", "0".repeat(64))),
    };
    assert_eq!(
        write_workspace_text(&config, &wrong).unwrap_err().code,
        UniversalExecErrorCode::RevisionMismatch
    );

    let write = write_workspace_text(
        &config,
        &WorkspaceWriteRequest {
            expected_digest: Some(read.digest),
            ..wrong
        },
    )
    .unwrap();
    assert_ne!(write.before_digest, Some(write.after_digest.clone()));
    let diff = workspace_diff(
        &config,
        &WorkspaceDiffRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-1".to_string(),
            max_bytes: 4096,
        },
    )
    .unwrap();
    assert!(diff.diff.contains("-baseline"));
    assert!(diff.diff.contains("+changed"));
    assert_eq!(diff.changed_paths, vec!["README.md"]);
    assert_eq!(diff.modified_paths, vec!["README.md"]);
    assert!(diff.added_paths.is_empty());
    assert!(diff.deleted_paths.is_empty());
    assert!(diff.renamed_paths.is_empty());
    assert!(diff.untracked_paths.is_empty());
    assert_eq!(
        fs::read_to_string(source.join("README.md")).unwrap(),
        "baseline\n"
    );

    let outside = sandbox.root.join("outside");
    fs::create_dir_all(&outside).unwrap();
    symlink(&outside, workspace.join("escape")).unwrap();
    let escape = WorkspaceWriteRequest {
        schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
        workspace_id: "workspace-1".to_string(),
        relative_path: "escape/nested/payload".to_string(),
        content: "denied".to_string(),
        expected_digest: None,
    };
    assert_eq!(
        write_workspace_text(&config, &escape).unwrap_err().code,
        UniversalExecErrorCode::WorkspacePathDenied
    );
    assert!(!outside.join("nested").exists());

    remove_git_workspace(
        &config,
        &WorkspaceCloseRequest {
            age24_fence: None,
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: "workspace-1".to_string(),
            force: true,
            consumer_released: true,
            expected_source_state_digest: None,
        },
    )
    .unwrap();
}

#[test]
fn legacy_open_workspace_record_rejects_conflicting_persisted_identity() {
    let sandbox = Sandbox::new("workspace-legacy-id-conflict");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-legacy-id-conflict";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();

    let record_path = config.workspace_record_path(workspace_id);
    let mut record: serde_json::Value =
        serde_json::from_slice(&fs::read(&record_path).unwrap()).unwrap();
    record["workspaceId"] = serde_json::Value::String("different-workspace".to_string());
    write_json_atomic(&record_path, &record).unwrap();

    let error = load_workspace_record(&config, workspace_id).unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::MetadataCorrupt);
    assert_eq!(error.field.as_deref(), Some("workspaceId"));
}
