//! Compile with AIO_PROFILE set to an enrolled image. No network dependencies.
//! Only static messages can enter a diagnostic export. Never copy env or logs.
use std::env;
use std::fs;
use std::io;
use std::net::{Ipv4Addr, SocketAddrV4, TcpStream};
use std::process::ExitCode;
use std::time::Duration;

const APP: &str = env!("AIO_PROFILE");
const VERSION: &str = "0.1.0";

struct Check {
    name: &'static str,
    status: &'static str,
    advice: &'static str,
}

impl Check {
    fn new(name: &'static str, ok: bool, required: bool, advice: &'static str) -> Self {
        Self {
            name,
            status: if ok { "pass" } else if required { "fail" } else { "notice" },
            advice: if ok { "" } else { advice },
        }
    }
}

fn present(key: &str) -> bool {
    env::var(key).is_ok_and(|v| !v.trim().is_empty())
}

fn listening(port: u16) -> bool {
    let addr = SocketAddrV4::new(Ipv4Addr::LOCALHOST, port);
    TcpStream::connect_timeout(&addr.into(), Duration::from_millis(500)).is_ok()
}

fn inspect(live: bool) -> Vec<Check> {
    let mut checks = vec![];
    let mounts = fs::read_to_string("/proc/self/mountinfo").unwrap_or_default();
    let mounted = |path: &str| mounts.lines().any(|s| s.split_whitespace().nth(4) == Some(path));
    let fastcrw_ports;
    let ports: &[(&str, u16)] = match APP {
        "fastcrw-aio" => {
            checks.push(Check::new("storage", mounted("/config") && mounted("/data"), true,
                "Check the /config and /data mappings in Unraid before recreating the container."));
            checks.push(Check::new("search-configured", present("CRW_SEARCH__SEARXNG_URL"), false,
                "For search, set the optional SearXNG URL in Edit. Scraping can run without it."));
            let configured = env::var("CRW_SERVER__PORT").unwrap_or_default();
            let api = match configured.as_str() {
                "" => Some(3000),
                s => s.parse::<u16>().ok().filter(|p| *p != 0 && *p != 9222 && p.to_string() == s),
            };
            checks.push(Check::new("api-port", api.is_some(), true,
                "Use a valid internal API port and matching mapping. The current template targets 3000."));
            // Report an invalid port without falling back to an unrelated listener.
            fastcrw_ports = [("api", api.unwrap_or(0)), ("renderer", 9222)];
            &fastcrw_ports
        }
        "honcho-aio" => {
            checks.push(Check::new("storage", ["/data/postgres","/data/redis","/var/lib/honcho"]
                .iter().all(|p| mounted(p)), true, "Verify all three Honcho appdata mappings."));
            let models = ["CHAT_MODEL", "EMBEDDING_MODEL"];
            checks.push(Check::new("models", models.iter().all(|k| present(k)), true,
                "Set Chat Model and Embedding Model in provider/model format."));
            let local = models.iter().any(|k| env::var(k).is_ok_and(|v| v.starts_with("local/")));
            checks.push(Check::new("local-provider", !local || present("LOCAL_BASE_URL"), true,
                "Set Local Provider Base URL for local models."));
            &[("api",8000), ("postgres",5432), ("redis",6379)]
        }
        "gbrain-aio" => {
            let single = env::var("AIO_APPDATA").unwrap_or_default();
            let split = ["/data/postgres","/var/lib/gbrain","/config/caddy"].iter().all(|p| mounted(p));
            checks.push(Check::new("storage", if single.is_empty() { split } else { mounted(&single) },
                true, "Check Appdata Root and Appdata Mode. Preserve the existing database."));
            checks.push(Check::new("brain", mounted("/source/brain") || mounted("/my-brain"), true,
                "Verify the existing Brain Path before changing the template."));
            checks.push(Check::new("layout", !single.is_empty() && !mounted("/my-brain"), false,
                "Legacy settings detected. Verify file locations and backups before changing mounts."));
            checks.push(Check::new("lan-address", present("GBRAIN_LAN_BIND"), true,
                "Set the Unraid LAN address in the template."));
            &[("api",3131), ("https-listener",3132), ("postgres",5432)]
        }
        "template-aio" => {
            checks.push(Check::new("storage", mounted("/config") && mounted("/data"), true,
                "Check the two writable instance directories in the template."));
            &[("api",8080)]
        }
        _ => unreachable!(),
    };
    if matches!(APP, "honcho-aio" | "gbrain-aio") {
        let enabled = env::var("AIO_BACKUP_ENABLED").is_ok_and(|v| v == "true");
        checks.push(Check::new("backup-storage", mounted("/backups"), enabled,
            "Edit the Unraid container. Add a dedicated read-write Path to /backups. Leave scheduling off until a restore succeeds."));
        checks.push(Check::new("scheduled-backups", enabled, false,
            "Optional, off by default. In Edit add AIO_BACKUP_ENABLED=true after verifying storage. Retention defaults to 7 daily and 4 weekly."));
    }
    if live {
        for &(name, port) in ports {
            checks.push(Check::new(name, port != 0 && listening(port), true,
                "Local listener unavailable. Check startup logs and service settings."));
        }
    }
    checks
}

fn report(checks: &[Check]) -> String {
    // All strings here are fixed ASCII literals. Never interpolate raw app inputs.
    let fields = checks.iter().map(|c|
        format!(r#"{{"name":"{}","status":"{}","advice":"{}"}}"#, c.name,c.status,c.advice)
    ).collect::<Vec<_>>().join(",");
    format!(r#"{{"schema":1,"app":"{APP}","runtime":"{VERSION}","checks":[{fields}]}}"#)
}

fn run() -> io::Result<ExitCode> {
    if !matches!(APP, "fastcrw-aio" | "honcho-aio" | "gbrain-aio" | "template-aio") {
        return Ok(ExitCode::from(64));
    }
    let args: Vec<String> = env::args().skip(1).collect();
    let words: Vec<&str> = args.iter().map(String::as_str).collect();
    let (live, json) = match words.as_slice() {
        ["version"] | ["--version"] => {
            println!("aio {VERSION} ({APP})");
            return Ok(ExitCode::SUCCESS);
        }
        ["backup", "list" | "create" | "schedule"] |
        ["backup", "verify" | "restore", _] if matches!(APP, "gbrain-aio" | "honcho-aio") => {
            let status = std::process::Command::new("/usr/bin/python3")
                .args(["-I", "/usr/local/lib/aio-backup.py", APP])
                .args(&words[1..]).status()?;
            return Ok(if status.success() { ExitCode::SUCCESS } else { ExitCode::FAILURE });
        }
        ["doctor"] | ["status"] => (true, false),
        ["doctor", "--json"] | ["status", "--json"] => (true, true),
        ["config","validate"] => (false,false),
        ["config","validate","--json"] => (false,true),
        ["diagnostics","export"] => {
            println!("{}",report(&inspect(true)));
            return Ok(ExitCode::SUCCESS);
        }
        _ => {
            eprintln!("Usage: aio doctor|status [--json] | config validate [--json] | diagnostics export | version");
            return Ok(ExitCode::from(64));
        }
    };
    let checks = inspect(live);
    if json {
        println!("{}",report(&checks));
    } else {
        println!("{APP} | configuration and local listeners");
        for c in &checks { println!("{}  {}  {}",c.status,c.name,c.advice); }
        println!("Verify persistent host paths in Unraid. Mount presence alone cannot confirm persistence.");
    }
    Ok(if checks.iter().any(|c| c.status == "fail") { ExitCode::FAILURE } else { ExitCode::SUCCESS })
}

fn main() -> ExitCode {
    run().unwrap_or(ExitCode::FAILURE)
}
