//! Private Linux owner projection of the original three wake v2 transactions.
//! No public TCP route, queue, data plane credential, or retry of a query.
use super::pg_auth::{optional_env, PgAuth};
use super::wake_authority::{Authority, Peer, Standing};
use axum::extract::{connect_info::Connected, ConnectInfo};
use axum::serve::IncomingStream;
use postgres::{config::Host, Client, Config, NoTls};
use rmcp::handler::server::common::{schema_for_input, schema_for_output};
use rmcp::model::*;
use rmcp::service::RequestContext;
use rmcp::transport::streamable_http_server::{
    session::local::LocalSessionManager, StreamableHttpServerConfig, StreamableHttpService,
};
use rmcp::{ErrorData as McpError, RoleServer, ServerHandler};
use schemars::JsonSchema;
use serde::{Deserialize, Serialize};
use serde_json::json;
use std::ffi::OsStr;
use std::fs::{self, File, OpenOptions};
use std::os::fd::AsRawFd;
use std::os::unix::ffi::OsStrExt;
use std::os::unix::fs::{chown, FileTypeExt, MetadataExt, OpenOptionsExt, PermissionsExt};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::time::Duration;
use tokio::net::UnixListener;
use tokio_util::sync::CancellationToken;
use uuid::Uuid;

#[derive(Clone)]
struct SocketPeer(Option<Peer>);
impl Connected<IncomingStream<'_, UnixListener>> for SocketPeer {
    fn connect_info(stream: IncomingStream<'_, UnixListener>) -> Self {
        Self(Peer::from_accepted(stream.io()).ok())
    }
}
#[derive(Clone)]
struct Admission {
    peer: Peer,
    authority: Authority,
    standing: Standing,
}
impl Admission {
    fn still_current(&self) -> bool {
        self.authority.still_current(&self.peer, &self.standing)
    }
}
fn unauthorized() -> axum::response::Response {
    axum::response::Response::builder()
        .status(401)
        .body(axum::body::Body::empty())
        .unwrap()
}

fn managed_socket_names(path: &Path) -> Result<Vec<&OsStr>, WakeUnavailable> {
    // Check the spelling, not Path equality (which normalizes separators and dots).
    let tail = path
        .as_os_str()
        .as_bytes()
        .strip_prefix(b"/run/")
        .ok_or(WakeUnavailable::SocketCustody)?;
    let names: Vec<_> = tail.split(|&b| b == b'/').collect();
    if names.len() < 2
        || names
            .iter()
            .any(|name| name.is_empty() || *name == b"." || *name == b".." || name.contains(&0))
    {
        return Err(WakeUnavailable::SocketCustody);
    }
    Ok(names.into_iter().map(OsStr::from_bytes).collect())
}

fn root_directory_mode(uid: u32, mode: u32) -> bool {
    uid == 0 && mode & 0o022 == 0
}

fn fd_child(parent: &File, name: &OsStr) -> PathBuf {
    PathBuf::from("/proc/self/fd")
        .join(parent.as_raw_fd().to_string())
        .join(name)
}

fn open_managed_directory(path: &Path) -> Result<File, WakeUnavailable> {
    let err = |_| WakeUnavailable::SocketCustody;
    let directory = OpenOptions::new()
        .read(true)
        .custom_flags(libc::O_DIRECTORY | libc::O_NOFOLLOW | libc::O_CLOEXEC)
        .open(path)
        .map_err(err)?;
    let m = directory.metadata().map_err(err)?;
    if !m.is_dir() || !root_directory_mode(m.uid(), m.mode()) {
        return Err(WakeUnavailable::SocketCustody);
    }
    Ok(directory)
}

fn pin_socket_parent(path: &Path, gid: u32) -> Result<(File, PathBuf), WakeUnavailable> {
    let names = managed_socket_names(path)?;
    let (basename, parents) = names.split_last().ok_or(WakeUnavailable::SocketCustody)?;
    let root = open_managed_directory(Path::new("/"))?;
    let mut directory = open_managed_directory(&fd_child(&root, OsStr::new("run")))?;
    for name in parents {
        directory = open_managed_directory(&fd_child(&directory, name))?;
    }
    let m = directory
        .metadata()
        .map_err(|_| WakeUnavailable::SocketCustody)?;
    if gid == 0 || m.gid() != gid || m.mode() & 0o777 != 0o750 {
        return Err(WakeUnavailable::SocketCustody);
    }
    let relative = fd_child(&directory, basename);
    Ok((directory, relative))
}

fn owned_socket_inode(path: &Path) -> Result<(u64, u64), WakeUnavailable> {
    let m = fs::symlink_metadata(path).map_err(|_| WakeUnavailable::SocketCustody)?;
    if !m.file_type().is_socket() || m.uid() != 0 || m.nlink() != 1 {
        return Err(WakeUnavailable::SocketCustody);
    }
    Ok((m.dev(), m.ino()))
}

struct SocketFile {
    _parent: File,
    path: PathBuf,
    inode: (u64, u64),
}
impl Drop for SocketFile {
    fn drop(&mut self) {
        if owned_socket_inode(&self.path).is_ok_and(|inode| inode == self.inode) {
            let _ = fs::remove_file(&self.path);
        }
    }
}

pub(super) struct WakePlane {
    socket: SocketFile,
    listener: UnixListener,
    router: axum::Router,
}

#[derive(Clone, Copy, Debug)]
enum WakeUnavailable {
    Configuration,
    SocketCustody,
    SocketBind,
    OwnerAuthority,
    ListenerUnavailable,
}
impl WakeUnavailable {
    fn report(self) {
        let reason = match self {
            Self::Configuration => "configuration",
            Self::SocketCustody => "socket_custody",
            Self::SocketBind => "socket_bind",
            Self::OwnerAuthority => "owner_authority",
            Self::ListenerUnavailable => "listener_unavailable",
        };
        eprintln!("{}", json!({"kind":"WakeUnavailable","reason":reason}));
    }
}
impl std::fmt::Display for WakeUnavailable {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        write!(f, "{self:?}")
    }
}
impl std::error::Error for WakeUnavailable {}

impl WakePlane {
    pub(super) fn activate(normal: &PgAuth, harness: Option<&PgAuth>) -> Option<Self> {
        match Self::bind(normal, harness) {
            Ok(plane) => plane,
            Err(error) => {
                error
                    .downcast_ref::<WakeUnavailable>()
                    .copied()
                    .unwrap_or(WakeUnavailable::Configuration)
                    .report();
                None
            }
        }
    }

    fn bind(
        normal: &PgAuth,
        harness: Option<&PgAuth>,
    ) -> Result<Option<Self>, Box<dyn std::error::Error>> {
        let keys = [
            "ORDIVON_PG_WAKE_SOCKET",
            "ORDIVON_PG_WAKE_GATEWAY_UNIT",
            "ORDIVON_PG_WAKE_SOCKET_GID",
            "ORDIVON_PG_WAKE_TOKEN_FILE",
            "ORDIVON_PG_WAKE_DSN_FILE",
            "ORDIVON_PG_WAKE_SCHEMA",
        ];
        if ["ORDIVON_PG_WAKE_GATEWAY_UID", "ORDIVON_PG_WAKE_GATEWAY_GID"]
            .iter()
            .any(|key| std::env::var_os(key).is_some())
        {
            return Err(WakeUnavailable::Configuration.into());
        }
        let vals = keys.map(optional_env);
        let [p, unit, gid, credential, dsn, schema] = vals
            .into_iter()
            .collect::<Result<Vec<_>, _>>()?
            .try_into()
            .map_err(|_| "invalid wake configuration count")?;
        let (Some(p), Some(unit), Some(gid), Some(credential), Some(dsn), Some(schema)) =
            (p, unit, gid, credential, dsn, schema)
        else {
            if keys.iter().all(|key| std::env::var_os(key).is_none()) {
                return Ok(None);
            }
            return Err("wake ingress configuration must be complete".into());
        };
        let path = PathBuf::from(p);
        let socket_gid = gid.parse::<u32>()?;
        let (parent, owned_path) = pin_socket_parent(&path, socket_gid)?;
        let auth = normal.dedicated_wake_from_file(Path::new(&credential), harness)?;
        let postgres = WakeDb::new(Path::new(&dsn), schema)?;
        let authority = Authority::new(&unit).map_err(|_| WakeUnavailable::OwnerAuthority)?;
        let binding = (auth, authority);
        let native = WakeService {
            db: Arc::new(postgres),
        };
        let service: StreamableHttpService<WakeService, LocalSessionManager> =
            StreamableHttpService::new(
                move || Ok(native.clone()),
                Default::default(),
                StreamableHttpServerConfig::default()
                    .with_legacy_session_mode(false)
                    .with_json_response(true),
            );
        let router = axum::Router::new()
            .nest_service("/wake/mcp", service)
            .layer(axum::middleware::from_fn(
                move |mut request: axum::extract::Request, next: axum::middleware::Next| {
                    let (auth, authority) = binding.clone();
                    async move {
                        if !auth.authorized(request.headers()).await {
                            return unauthorized();
                        }
                        let Some(peer) = request
                            .extensions()
                            .get::<ConnectInfo<SocketPeer>>()
                            .and_then(|x| x.0 .0.clone())
                        else {
                            return unauthorized();
                        };
                        let observation = tokio::task::spawn_blocking(move || {
                            let standing = authority.observe(&peer)?;
                            Ok::<_, std::io::Error>(Admission {
                                peer,
                                authority,
                                standing,
                            })
                        })
                        .await;
                        let Ok(Ok(admission)) = observation else {
                            return unauthorized();
                        };
                        request.extensions_mut().insert(admission);
                        next.run(request).await
                    }
                },
            ))
            .layer(tower_http::limit::RequestBodyLimitLayer::new(16 * 1024));
        // Bind only in the pinned directory; never unlink to make room.
        let listener = UnixListener::bind(&owned_path).map_err(|_| WakeUnavailable::SocketBind)?;
        let socket = SocketFile {
            inode: owned_socket_inode(&owned_path)?,
            _parent: parent,
            path: owned_path,
        };
        if owned_socket_inode(&path)? != socket.inode {
            return Err(WakeUnavailable::SocketCustody.into());
        }
        chown(&socket.path, None, Some(socket_gid)).map_err(|_| WakeUnavailable::SocketCustody)?;
        fs::set_permissions(&socket.path, fs::Permissions::from_mode(0o660))
            .map_err(|_| WakeUnavailable::SocketCustody)?;
        Ok(Some(Self {
            socket,
            listener,
            router,
        }))
    }
}

pub(super) async fn serve(plane: Option<WakePlane>, stop: CancellationToken) {
    if let Some(WakePlane {
        socket: _socket,
        listener,
        router,
    }) = plane
    {
        let ending = stop.clone();
        let outcome = axum::serve(
            listener,
            router.into_make_service_with_connect_info::<SocketPeer>(),
        )
        .with_graceful_shutdown(stop.cancelled_owned())
        .await;
        if outcome.is_err() || !ending.is_cancelled() {
            WakeUnavailable::ListenerUnavailable.report();
        }
    }
}

struct WakeDb {
    config: Config,
    schema: String,
    client: Mutex<Option<Client>>,
}

impl Drop for WakeDb {
    fn drop(&mut self) {
        let client = self
            .client
            .get_mut()
            .unwrap_or_else(|e| e.into_inner())
            .take();
        if let Some(client) = client {
            // postgres::Client owns a synchronous runtime; do not drop it on
            // an async worker, including graceful owner listener retirement.
            if tokio::runtime::Handle::try_current().is_ok() {
                let _ = std::thread::spawn(move || drop(client)).join();
            } else {
                drop(client);
            }
        }
    }
}

impl WakeDb {
    fn new(dsn: &Path, schema: String) -> Result<Self, Box<dyn std::error::Error>> {
        if schema.is_empty()
            || schema.len() > 55
            || !schema.as_bytes()[0].is_ascii_lowercase()
            || !schema
                .bytes()
                .all(|x| x.is_ascii_lowercase() || x.is_ascii_digit() || x == b'_')
            || schema.starts_with("pg_")
            || matches!(schema.as_str(), "public" | "information_schema")
        {
            return Err("invalid wake API schema".into());
        }
        let mut config = ordivon_runtime_core::pg_admission::read_private_spawn_dsn(dsn)?
            .parse::<Config>()
            .map_err(|_| "invalid wake owner connection")?;
        if !matches!(config.get_hosts(), [Host::Unix(path)] if path.is_absolute())
            || !config.get_hostaddrs().is_empty()
            || config.get_ports().len() > 1
            || config.get_user().is_none_or(|name| name.is_empty())
            || config.get_password().is_some()
            || config.get_dbname().is_none()
            || config.get_options().is_some()
        {
            return Err(
                "wake owner requires only an explicitly provisioned local peer role".into(),
            );
        }
        config
            .connect_timeout(Duration::from_secs(3))
            .options(&format!(
                "-c search_path={schema},pg_temp -c statement_timeout=3000"
            ));
        Ok(Self {
            config,
            schema,
            client: Mutex::new(None),
        })
    }

    fn qualify_connection(&self, client: &mut Client) -> Result<(), McpError> {
        let mut observed = client
            .build_transaction()
            .read_only(true)
            .start()
            .map_err(|_| unavailable())?;
        let qualified: bool = observed
            .query_one(QUALIFY, &[&self.schema])
            .and_then(|row| row.try_get(0))
            .map_err(|_| unavailable())?;
        observed.commit().map_err(|_| unavailable())?;
        if qualified {
            Ok(())
        } else {
            Err(unavailable())
        }
    }

    fn qualify_catalog(&self, admission: &Admission) -> Result<(), McpError> {
        let mut client = self.client.lock().map_err(|_| unavailable())?;
        if !admission.still_current() {
            return Err(owner_unavailable());
        }
        if client.is_none() {
            *client = Some(self.config.connect(NoTls).map_err(|_| unavailable())?);
        }
        if let Err(error) = self.qualify_connection(client.as_mut().ok_or_else(unavailable)?) {
            client.take();
            return Err(error);
        }
        if admission.still_current() {
            Ok(())
        } else {
            Err(owner_unavailable())
        }
    }

    fn run(&self, op: Operation, admission: &Admission) -> Result<serde_json::Value, McpError> {
        let mut client = self.client.lock().map_err(|_| unavailable())?;
        if client.is_none() {
            let mut c = self.config.connect(NoTls).map_err(|_| unavailable())?;
            self.qualify_connection(&mut c)?;
            *client = Some(c);
        }
        // Reobserve the accepted peer and exact original manager incarnation
        // after lock admission and lazy DB qualification, before each SQL action.
        if !admission.still_current() {
            return Err(owner_unavailable());
        }
        let result = op.execute(client.as_mut().ok_or_else(unavailable)?);
        if result.is_err() {
            // Do not retry even when SQL may have committed before wire loss.
            client.take();
        }
        result.map_err(|_| reconcile())
    }
}

const QUALIFY: &str = "
SELECT current_schema()::text=$1 AND current_user=session_user AND inet_server_addr() IS NULL
AND current_setting('transaction_read_only')='on'
AND NOT has_schema_privilege(current_schema(),'CREATE')
AND NOT EXISTS (SELECT FROM pg_roles WHERE rolname=current_user
     AND (rolsuper OR rolcreaterole OR rolcreatedb OR rolreplication OR rolbypassrls))
AND NOT EXISTS (SELECT FROM pg_auth_members WHERE member=current_user::regrole)
AND NOT EXISTS (SELECT FROM pg_namespace n WHERE n.nspname::text<>$1
     AND n.nspname NOT LIKE 'pg_%' AND n.nspname NOT IN ('public','information_schema')
     AND has_schema_privilege(n.oid,'USAGE'))
AND NOT EXISTS (SELECT FROM pg_class c WHERE c.relnamespace=current_schema()::regnamespace
     AND c.relkind IN ('r','v','m','p','f')
     AND (has_table_privilege(c.oid,'SELECT,INSERT,UPDATE,DELETE,TRUNCATE,REFERENCES,TRIGGER')
       OR has_any_column_privilege(c.oid,'SELECT,INSERT,UPDATE,REFERENCES')))
AND NOT EXISTS (SELECT FROM pg_proc p WHERE p.pronamespace=current_schema()::regnamespace
     AND p.oid NOT IN ('wake_pilot_claim(integer)'::regprocedure, 'wake_pilot_current(text,uuid)'::regprocedure,
                       'wake_pilot_finish(text,uuid,text)'::regprocedure) AND has_function_privilege(p.oid,'EXECUTE'))
AND 3=(SELECT count(*) FROM pg_proc p WHERE p.pronamespace=current_schema()::regnamespace
     AND p.prosecdef
     AND p.oid IN ('wake_pilot_claim(integer)'::regprocedure,'wake_pilot_current(text,uuid)'::regprocedure,
                   'wake_pilot_finish(text,uuid,text)'::regprocedure))
AND has_function_privilege('wake_pilot_claim(integer)','EXECUTE')
AND has_function_privilege('wake_pilot_current(text,uuid)','EXECUTE')
AND has_function_privilege('wake_pilot_finish(text,uuid,text)','EXECUTE')";

fn unavailable() -> McpError {
    McpError::new(
        ErrorCode(-32061),
        "WakeStoreUnavailable",
        Some(json!({"commitState":"not_started","retryClass":"observe_then_reassess"})),
    )
}
fn owner_unavailable() -> McpError {
    McpError::new(
        ErrorCode(-32063),
        "WakeOwnerStandingUnavailable",
        Some(json!({"commitState":"not_started","retryClass":"observe_then_reassess"})),
    )
}

fn reconcile() -> McpError {
    McpError::new(
        ErrorCode(-32062),
        "WakeEffectRequiresReconciliation",
        Some(json!({"commitState":"unknown","retryClass":"reconcile_first"})),
    )
}

#[derive(Clone)]
struct WakeService {
    db: Arc<WakeDb>,
}

#[derive(Deserialize, JsonSchema)]
#[serde(deny_unknown_fields)]
struct Claim {}
#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Binding {
    event_id: String,
    #[schemars(with = "String")]
    lease_token: Uuid,
}
#[derive(Deserialize, JsonSchema)]
#[serde(rename_all = "camelCase", deny_unknown_fields)]
struct Finish {
    event_id: String,
    #[schemars(with = "String")]
    lease_token: Uuid,
    outcome: Outcome,
}
#[derive(Deserialize, JsonSchema)]
#[serde(tag = "kind", rename_all = "snake_case", deny_unknown_fields)]
enum Outcome {
    SendStarted,
    Accepted,
    Duplicate,
    Expired,
    NoSubscription,
    Denied,
    Conflict,
    Timeout,
    Network,
    HttpStatus { status: u16 },
}
impl Outcome {
    fn db_value(self) -> Result<String, McpError> {
        Ok(match self {
            Self::SendStarted => "send_started",
            Self::Accepted => "accepted",
            Self::Duplicate => "duplicate",
            Self::Expired => "expired",
            Self::NoSubscription => "no_subscription",
            Self::Denied => "denied",
            Self::Conflict => "conflict",
            Self::Timeout => "timeout",
            Self::Network => "network",
            Self::HttpStatus { status } if matches!(status, 100..=199 | 300..=599) => {
                return Ok(format!("http_{status}"))
            }
            Self::HttpStatus { .. } => {
                return Err(McpError::invalid_params(
                    "invalid wake HTTP failure status",
                    None,
                ))
            }
        }
        .to_owned())
    }
}
#[derive(Serialize, JsonSchema)]
#[serde(rename_all = "camelCase")]
struct Event {
    event_id: String,
    runtime_id: String,
    job_id: String,
    event_sequence: i64,
    topic_id: String,
    revision: i64,
    status: String,
    timestamp: String,
    lease_token: String,
}
#[derive(Serialize, JsonSchema)]
struct ClaimResult {
    event: Option<Event>,
}
#[derive(Serialize, JsonSchema)]
struct CurrentResult {
    current: bool,
}
#[derive(Serialize, JsonSchema)]
struct FinishResult {
    committed: bool,
}

enum Operation {
    Claim,
    Current(Binding),
    Finish(Binding, String),
}
impl Operation {
    fn execute(self, db: &mut Client) -> Result<serde_json::Value, postgres::Error> {
        Ok(match self {
            Self::Claim => {
                let event = db.query_opt(
                    "SELECT event_id,runtime_id,job_id,event_sequence,topic_id,revision,status,\
                     to_char(\"timestamp\" AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.MS\"Z\"'),lease_token::text \
                     FROM wake_pilot_claim(2)", &[])?.
                    map(|r| Event { event_id:r.get(0), runtime_id:r.get(1), job_id:r.get(2),
                        event_sequence:r.get(3), topic_id:r.get(4), revision:r.get(5), status:r.get(6),
                        timestamp:r.get(7), lease_token:r.get(8) });
                json!(ClaimResult { event })
            }
            Self::Current(b) => json!(CurrentResult {
                current: db
                    .query_one(
                        "SELECT wake_pilot_current($1,$2::text::uuid)",
                        &[&b.event_id, &b.lease_token.to_string()]
                    )?
                    .get(0)
            }),
            Self::Finish(b, outcome) => json!(FinishResult {
                committed: db
                    .query_one(
                        "SELECT wake_pilot_finish($1,$2::text::uuid,$3)",
                        &[&b.event_id, &b.lease_token.to_string(), &outcome]
                    )?
                    .get(0)
            }),
        })
    }

    fn decode(p: CallToolRequestParams) -> Result<Self, McpError> {
        let args = serde_json::Value::Object(p.arguments.unwrap_or_default());
        let invalid = |_| McpError::invalid_params("invalid typed wake operation", None);
        let op = match p.name.as_ref() {
            "wake.claim" => {
                let _: Claim = serde_json::from_value(args).map_err(invalid)?;
                Self::Claim
            }
            "wake.current" => Self::Current(serde_json::from_value(args).map_err(invalid)?),
            "wake.finish" => {
                let p: Finish = serde_json::from_value(args).map_err(invalid)?;
                Self::Finish(
                    Binding {
                        event_id: p.event_id,
                        lease_token: p.lease_token,
                    },
                    p.outcome.db_value()?,
                )
            }
            _ => return Err(McpError::invalid_params("not a wake owner operation", None)),
        };
        if let Self::Current(b) | Self::Finish(b, _) = &op {
            if b.event_id.len() > 256
                || !b.event_id.starts_with("runtime/")
                || b.lease_token.is_nil()
            {
                return Err(McpError::invalid_params("invalid wake event binding", None));
            }
        }
        Ok(op)
    }
}

fn tool<I: JsonSchema + 'static, O: JsonSchema + 'static>(
    name: &'static str,
    description: &'static str,
) -> Tool {
    Tool::new(
        name,
        description,
        schema_for_input::<I>().expect("object schema"),
    )
    .with_raw_output_schema(schema_for_output::<O>())
}

fn request_admission(ctx: &RequestContext<RoleServer>) -> Result<Admission, McpError> {
    ctx.extensions
        .get::<axum::http::request::Parts>()
        .and_then(|parts| parts.extensions.get::<Admission>())
        .cloned()
        .ok_or_else(owner_unavailable)
}

impl ServerHandler for WakeService {
    fn get_info(&self) -> ServerConfig {
        ServerConfig::new(ServerCapabilities::builder().enable_tools().build()).with_server_info(
            Implementation::new("ordivon-runtime-wake-owner", env!("CARGO_PKG_VERSION")),
        )
    }
    fn supported_protocol_versions(&self) -> std::borrow::Cow<'static, [ProtocolVersion]> {
        std::borrow::Cow::Borrowed(&[
            ProtocolVersion::V_2026_07_28,
            ProtocolVersion::V_2025_11_25,
            ProtocolVersion::V_2025_06_18,
        ])
    }
    async fn list_tools(
        &self,
        _: Option<PaginatedRequestParams>,
        ctx: RequestContext<RoleServer>,
    ) -> Result<ListToolsResult, McpError> {
        let admission = request_admission(&ctx)?;
        let db = self.db.clone();
        tokio::task::spawn_blocking(move || db.qualify_catalog(&admission))
            .await
            .map_err(|_| unavailable())??;
        Ok(ListToolsResult::with_all_items(vec![
            tool::<Claim, ClaimResult>("wake.claim", "Claim at most one wake v2 event."),
            tool::<Binding, CurrentResult>("wake.current", "Check the original exact token."),
            tool::<Finish, FinishResult>(
                "wake.finish",
                "Commit one typed outcome for the exact token.",
            ),
        ])
        .with_ttl_ms(0)
        .with_cache_scope(CacheScope::Private))
    }
    async fn call_tool(
        &self,
        req: CallToolRequestParams,
        ctx: RequestContext<RoleServer>,
    ) -> Result<CallToolResponse, McpError> {
        let admission = request_admission(&ctx)?;
        let op = Operation::decode(req)?;
        let db = self.db.clone();
        let response = tokio::task::spawn_blocking(move || db.run(op, &admission))
            .await
            .map_err(|_| reconcile())??;
        Ok(CallToolResponse::Complete(CallToolResult::structured(
            response,
        )))
    }
}

#[cfg(test)]
mod configuration_tests {
    use super::{managed_socket_names, root_directory_mode};
    use std::{ffi::OsStr, path::Path};

    #[test]
    fn trusted_run_path_accepts_only_canonically_spelled_dedicated_socket() {
        let accepted = managed_socket_names(Path::new("/run/ordivon-wake/gateway.sock")).unwrap();
        assert_eq!(
            accepted,
            [OsStr::new("ordivon-wake"), OsStr::new("gateway.sock")]
        );
        for disallowed in [
            "run/ordivon-wake/gateway.sock",
            "/var/run/ordivon-wake/gateway.sock",
            "/runtime/ordivon-wake/gateway.sock",
            "/run/gateway.sock",
            "/run/ordivon-wake//gateway.sock",
            "/run/ordivon-wake/./gateway.sock",
            "/run/ordivon-wake/../gateway.sock",
            "/run/ordivon-wake/gateway.sock/",
        ] {
            assert!(managed_socket_names(Path::new(disallowed)).is_err());
        }
    }

    #[test]
    fn every_managed_directory_requires_root_and_no_shared_write() {
        assert!(root_directory_mode(0, 0o755));
        assert!(root_directory_mode(0, 0o750));
        for (uid, mode) in [(1, 0o750), (0, 0o775), (0, 0o757), (0, 0o1777)] {
            assert!(!root_directory_mode(uid, mode));
        }
    }
}
