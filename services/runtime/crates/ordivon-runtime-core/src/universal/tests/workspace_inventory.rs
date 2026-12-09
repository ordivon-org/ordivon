use super::*;

#[test]
fn workspace_diff_includes_staged_changes_and_workspace_listing_recovers_open_handles() {
    let sandbox = Sandbox::new("workspace-list");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-list";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("README.md"), "staged\n").unwrap();
    run_git(&workspace, ["add", "README.md"]);
    let diff = workspace_diff(
        &config,
        &WorkspaceDiffRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            max_bytes: 4096,
        },
    )
    .unwrap();
    assert!(diff.diff.contains("+staged"));
    assert_eq!(diff.changed_paths, vec!["README.md"]);
    assert_eq!(diff.modified_paths, vec!["README.md"]);

    let stale_id = "workspace-list-stale";
    create_git_workspace(
        &config,
        &GitWorkspaceCreateRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: stale_id.to_string(),
            source_repo: source.to_string_lossy().into_owned(),
            source_revision: "HEAD".to_string(),
        },
    )
    .unwrap();
    run_git(
        &source,
        [
            "worktree",
            "remove",
            "--force",
            config.workspace_path(stale_id).to_str().unwrap(),
        ],
    );

    let inventory = list_open_workspace_record_inventory(&config).unwrap();
    assert!(inventory.issues.is_empty());
    assert_eq!(inventory.records.len(), 1);
    assert_eq!(inventory.records[0].workspace_id, workspace_id);
}

#[test]
fn workspace_diff_keeps_complete_path_sets_beyond_legacy_caps() {
    let sandbox = Sandbox::new("workspace-large-path-set");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    for index in 0..520 {
        fs::write(source.join(format!("tracked-{index:03}.txt")), "base\n").unwrap();
    }
    run_git(&source, ["add", "."]);
    run_git(&source, ["commit", "-qm", "add large path fixture"]);
    let config = sandbox.config();
    let workspace_id = "workspace-large-path-set";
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
    let workspace = config.workspace_path(workspace_id);
    for index in 0..520 {
        fs::write(
            workspace.join(format!("tracked-{index:03}.txt")),
            format!("changed-{index}\n"),
        )
        .unwrap();
    }
    for index in 0..300 {
        fs::write(
            workspace.join(format!("untracked-{index:03}.txt")),
            format!("new-{index}\n"),
        )
        .unwrap();
    }

    let diff = workspace_diff(
        &config,
        &WorkspaceDiffRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            max_bytes: 1024,
        },
    )
    .unwrap();
    assert!(diff.truncated);
    assert_eq!(diff.changed_paths.len(), 520);
    assert_eq!(diff.modified_paths.len(), 520);
    assert_eq!(diff.untracked_paths.len(), 300);
}

#[test]
fn workspace_diff_reports_structured_modified_added_deleted_and_renamed_paths() {
    let sandbox = Sandbox::new("workspace-structured-diff");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    fs::write(source.join("old-name.txt"), "rename me\n").unwrap();
    fs::write(source.join("delete-me.txt"), "delete me\n").unwrap();
    run_git(&source, ["add", "old-name.txt", "delete-me.txt"]);
    run_git(&source, ["commit", "-qm", "add diff fixtures"]);
    let config = sandbox.config();
    let workspace_id = "workspace-structured-diff";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("README.md"), "modified\n").unwrap();
    fs::write(workspace.join("added.txt"), "new unique bytes\n").unwrap();
    run_git(&workspace, ["add", "added.txt"]);
    fs::remove_file(workspace.join("delete-me.txt")).unwrap();
    run_git(&workspace, ["mv", "old-name.txt", "renamed.txt"]);
    fs::write(workspace.join("untracked.txt"), "untracked\n").unwrap();

    let diff = workspace_diff(
        &config,
        &WorkspaceDiffRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            max_bytes: 64 * 1024,
        },
    )
    .unwrap();
    assert_eq!(
        diff.changed_paths,
        vec![
            "README.md",
            "added.txt",
            "delete-me.txt",
            "old-name.txt",
            "renamed.txt",
        ]
    );
    assert_eq!(diff.modified_paths, vec!["README.md"]);
    assert_eq!(diff.added_paths, vec!["added.txt"]);
    assert_eq!(diff.deleted_paths, vec!["delete-me.txt"]);
    assert_eq!(
        diff.renamed_paths,
        vec![WorkspaceRenamedPath {
            from_path: "old-name.txt".to_string(),
            to_path: "renamed.txt".to_string(),
        }]
    );
    assert_eq!(diff.untracked_paths, vec!["untracked.txt"]);
}

#[test]
fn workspace_changes_pages_across_tracked_and_untracked_without_loss() {
    let sandbox = Sandbox::new("workspace-changes-pages");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    for index in 0..150 {
        fs::write(
            source.join(format!("tracked-{index:03}.txt")),
            format!("before-{index}\n"),
        )
        .unwrap();
    }
    run_git(&source, ["add", "."]);
    run_git(&source, ["commit", "-qm", "add tracked page fixtures"]);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-pages";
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
    let workspace = config.workspace_path(workspace_id);
    for index in 0..150 {
        fs::write(
            workspace.join(format!("tracked-{index:03}.txt")),
            format!("after-{index}\n"),
        )
        .unwrap();
    }
    for index in 0..90 {
        fs::write(
            workspace.join(format!("untracked-{index:03}.txt")),
            format!("new-{index}\n"),
        )
        .unwrap();
    }

    let mut cursor = None;
    let mut observed = Vec::new();
    let mut change_set_digest = None;
    for _ in 0..32 {
        let page = workspace_changes_page(
            &config,
            &WorkspaceChangePageRequest {
                schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
                workspace_id: workspace_id.to_string(),
                limit: 17,
                max_bytes: 4096,
                cursor: cursor.clone(),
            },
        )
        .unwrap();
        assert!(page.entries.len() <= 17);
        assert!(page.entry_bytes <= 4096);
        assert_eq!(page.total_entries, 240);
        assert_eq!(
            page.remaining_entries + page.entries.len() as u64,
            240 - observed.len() as u64
        );
        if let Some(expected) = &change_set_digest {
            assert_eq!(&page.change_set_digest, expected);
        } else {
            change_set_digest = Some(page.change_set_digest.clone());
        }
        observed.extend(page.entries);
        if page.complete {
            assert!(page.next_cursor.is_none());
            break;
        }
        cursor = page.next_cursor;
    }

    assert_eq!(observed.len(), 240);
    let modified: BTreeSet<_> = observed
        .iter()
        .filter(|entry| entry.kind == WorkspaceChangeKind::Modified)
        .map(|entry| entry.path.clone())
        .collect();
    let untracked: BTreeSet<_> = observed
        .iter()
        .filter(|entry| entry.kind == WorkspaceChangeKind::Untracked)
        .map(|entry| entry.path.clone())
        .collect();
    assert_eq!(modified.len(), 150);
    assert_eq!(untracked.len(), 90);
    assert!(modified.contains("tracked-000.txt"));
    assert!(modified.contains("tracked-149.txt"));
    assert!(untracked.contains("untracked-000.txt"));
    assert!(untracked.contains("untracked-089.txt"));
}

#[test]
fn workspace_changes_cursor_fails_closed_after_workspace_drift() {
    let sandbox = Sandbox::new("workspace-changes-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-drift";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("one.txt"), "one\n").unwrap();
    fs::write(workspace.join("two.txt"), "two\n").unwrap();
    let first = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: None,
        },
    )
    .unwrap();
    let cursor = first.next_cursor.expect("continuation cursor");
    fs::write(workspace.join("three.txt"), "three\n").unwrap();
    let error = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: Some(cursor),
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::WorkspaceStateMismatch);
    assert_eq!(error.field.as_deref(), Some("cursor.changeSetDigest"));
}

#[test]
fn workspace_changes_represents_staged_rename_as_delete_plus_add() {
    let sandbox = Sandbox::new("workspace-changes-atomic-rename");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    fs::write(source.join("old-name.txt"), "rename body\n").unwrap();
    run_git(&source, ["add", "."]);
    run_git(&source, ["commit", "-qm", "add rename fixture"]);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-atomic-rename";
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
    let workspace = config.workspace_path(workspace_id);
    fs::rename(
        workspace.join("old-name.txt"),
        workspace.join("new-name.txt"),
    )
    .unwrap();
    run_git(&workspace, ["add", "-A"]);
    let page = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 8,
            max_bytes: 4096,
            cursor: None,
        },
    )
    .unwrap();
    assert!(page.complete);
    assert_eq!(page.total_entries, 2);
    assert_eq!(page.remaining_entries, 0);
    let observed: BTreeSet<_> = page
        .entries
        .into_iter()
        .map(|entry| (entry.kind, entry.path))
        .collect();
    assert_eq!(
        observed,
        BTreeSet::from([
            (WorkspaceChangeKind::Added, "new-name.txt".to_string()),
            (WorkspaceChangeKind::Deleted, "old-name.txt".to_string()),
        ])
    );
}

#[test]
fn workspace_changes_rejects_forged_after_path_kind() {
    let sandbox = Sandbox::new("workspace-changes-forged-cursor");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-forged-cursor";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("one.txt"), "one\n").unwrap();
    fs::write(workspace.join("two.txt"), "two\n").unwrap();

    let first = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: None,
        },
    )
    .unwrap();
    let mut cursor = first.next_cursor.expect("continuation cursor");
    cursor.after_path = "definitely-not-a-change-member.txt".to_string();
    cursor.after_kind = WorkspaceChangeKind::Modified;

    let error = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: Some(cursor),
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::WorkspaceStateMismatch);
    assert_eq!(error.field.as_deref(), Some("cursor.afterPath"));
}

#[test]
fn workspace_changes_cursor_survives_content_only_drift_with_same_change_set() {
    let sandbox = Sandbox::new("workspace-changes-content-only-drift");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-content-only-drift";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join("README.md"), "first modified body\n").unwrap();
    fs::write(workspace.join("untracked.txt"), "first untracked body\n").unwrap();

    let first = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: None,
        },
    )
    .unwrap();
    let cursor = first.next_cursor.clone().expect("continuation cursor");

    fs::write(
        workspace.join("README.md"),
        "second modified body with different bytes\n",
    )
    .unwrap();
    fs::write(
        workspace.join("untracked.txt"),
        "second untracked body with different bytes\n",
    )
    .unwrap();

    let second = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 1,
            max_bytes: 4096,
            cursor: Some(cursor.clone()),
        },
    )
    .unwrap();
    assert_eq!(second.change_set_digest, cursor.change_set_digest);
    assert_eq!(second.entries.len(), 1);
    assert!(second.complete);
    assert!(second.next_cursor.is_none());
}

#[test]
fn workspace_changes_rejects_an_entry_larger_than_page_byte_budget() {
    let sandbox = Sandbox::new("workspace-changes-entry-budget");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-changes-entry-budget";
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
    let workspace = config.workspace_path(workspace_id);
    fs::write(workspace.join(format!("{}.txt", "x".repeat(120))), "x\n").unwrap();
    let error = workspace_changes_page(
        &config,
        &WorkspaceChangePageRequest {
            schema_version: UNIVERSAL_EXEC_SCHEMA_VERSION,
            workspace_id: workspace_id.to_string(),
            limit: 8,
            max_bytes: 16,
            cursor: None,
        },
    )
    .unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::OutputLimitExceeded);
    assert_eq!(error.field.as_deref(), Some("maxBytes"));
}

#[test]
fn current_workspace_inventory_read_does_not_create_missing_store() {
    let root = std::env::temp_dir().join(format!(
        "ordivon-list-readonly-missing-store-{}-{}",
        std::process::id(),
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .unwrap()
            .as_nanos()
    ));
    let config = UniversalExecutorConfig {
        store_root: root.join("runtime"),
        workspace_root: None,
        workspace_uid: None,
        workspace_gid: None,
        runner_path: Some(PathBuf::from("/usr/bin/true")),
        allowed_executable_roots: vec![PathBuf::from("/usr/bin")],
        max_runtime_ms: 60_000,
        max_output_bytes: 1_048_576,
    };
    assert!(!config.store_root.exists());
    let error = list_open_workspace_record_inventory(&config).unwrap_err();
    assert_eq!(error.code, UniversalExecErrorCode::IoError);
    assert!(!config.store_root.exists());
}

#[test]
fn workspace_head_and_dirty_probe_combines_detached_head_and_worktree_state() {
    let sandbox = Sandbox::new("workspace-head-dirty-probe");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    fs::write(source.join(".gitignore"), "*.cache\n").unwrap();
    run_git(&source, ["add", ".gitignore"]);
    run_git(&source, ["commit", "-qm", "ignore cache"]);
    let expected = git_text(&source, ["rev-parse", "HEAD"]);
    let config = sandbox.config();
    let workspace_id = "workspace-head-dirty-probe";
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
    let workspace = config.workspace_path(workspace_id);
    let (head, mode, dirty) = workspace_head_and_dirty_at(&workspace).unwrap();
    assert_eq!(head, expected);
    assert_eq!(mode, WorkspaceHeadMode::Detached);
    assert!(!dirty);

    fs::write(workspace.join("compiler.cache"), "ignored").unwrap();
    let (head, mode, dirty) = workspace_head_and_dirty_at(&workspace).unwrap();
    assert_eq!(head, expected);
    assert_eq!(mode, WorkspaceHeadMode::Detached);
    assert!(!dirty);

    fs::write(workspace.join("untracked.txt"), "visible").unwrap();
    let (head, mode, dirty) = workspace_head_and_dirty_at(&workspace).unwrap();
    assert_eq!(head, expected);
    assert_eq!(mode, WorkspaceHeadMode::Detached);
    assert!(dirty);

    run_git(&workspace, ["switch", "-c", "head-mode-positive-control"]);
    let (head, mode, dirty) = workspace_head_and_dirty_at(&workspace).unwrap();
    assert_eq!(head, expected);
    assert_eq!(mode, WorkspaceHeadMode::Branch);
    assert!(dirty);
}

#[test]
fn workspace_source_state_digest_tracks_source_but_ignores_ignored_cache() {
    let sandbox = Sandbox::new("source-state");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    fs::write(source.join(".gitignore"), "*.cache\n").unwrap();
    run_git(&source, ["add", ".gitignore"]);
    run_git(&source, ["commit", "-qm", "ignore cache"]);
    let config = sandbox.config();
    let workspace_id = "workspace-source-state";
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
    let workspace = config.workspace_path(workspace_id);

    let baseline = workspace_source_state_digest(&config, workspace_id).unwrap();
    fs::write(workspace.join("compiler.cache"), "ignored bytes").unwrap();
    assert_eq!(
        workspace_source_state_digest(&config, workspace_id).unwrap(),
        baseline
    );

    fs::write(workspace.join("README.md"), "tracked change\n").unwrap();
    let unstaged = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(unstaged, baseline);
    run_git(&workspace, ["add", "README.md"]);
    let staged = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(staged, unstaged);
    run_git(&workspace, ["reset", "-q", "HEAD", "--", "README.md"]);
    assert_eq!(
        workspace_source_state_digest(&config, workspace_id).unwrap(),
        unstaged
    );

    fs::write(workspace.join("new-source.txt"), "first").unwrap();
    let untracked_first = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(untracked_first, unstaged);
    fs::write(workspace.join("new-source.txt"), "second").unwrap();
    let untracked_second = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(untracked_second, untracked_first);

    symlink("README.md", workspace.join("source-link")).unwrap();
    assert_ne!(
        workspace_source_state_digest(&config, workspace_id).unwrap(),
        untracked_second
    );
}

#[test]
fn workspace_source_state_cannot_be_blinded_by_git_index_flags() {
    let sandbox = Sandbox::new("source-state-index-flags");
    let source = sandbox.root.join("source");
    init_git_repo(&source);
    let config = sandbox.config();
    let workspace_id = "workspace-source-state-index-flags";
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
    let workspace = config.workspace_path(workspace_id);
    let baseline = workspace_source_state_digest(&config, workspace_id).unwrap();

    run_git(
        &workspace,
        ["update-index", "--assume-unchanged", "README.md"],
    );
    let assume_flag = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(assume_flag, baseline);
    fs::write(
        workspace.join("README.md"),
        "hidden assume-unchanged bytes\n",
    )
    .unwrap();
    let hidden_assume = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(hidden_assume, assume_flag);

    run_git(
        &workspace,
        ["update-index", "--no-assume-unchanged", "README.md"],
    );
    run_git(&workspace, ["reset", "--hard", "-q", "HEAD"]);
    let restored = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_eq!(restored, baseline);

    run_git(&workspace, ["update-index", "--skip-worktree", "README.md"]);
    let skip_flag = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(skip_flag, baseline);
    fs::write(workspace.join("README.md"), "hidden skip-worktree bytes\n").unwrap();
    let hidden_skip = workspace_source_state_digest(&config, workspace_id).unwrap();
    assert_ne!(hidden_skip, skip_flag);
}
