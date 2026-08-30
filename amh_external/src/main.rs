use std::{path::PathBuf, thread, time::Duration};

use amh_external::{config::Config, engine::Engine, now_ms, store::Store};
use anyhow::{Context, Result};
use clap::{Args, Parser, Subcommand};

#[derive(Parser)]
#[command(version, about)]
struct Cli {
    #[arg(long, env = "AMH_EXTERNAL_CONFIG")]
    config: Option<PathBuf>,
    #[arg(long, env = "AMH_EXTERNAL_STATE")]
    state: PathBuf,
    #[command(subcommand)]
    command: Command,
}

#[derive(Subcommand)]
enum Command {
    Validate,
    Migrate(MigrateArgs),
    Job {
        #[command(subcommand)]
        command: JobCommand,
    },
    Resident {
        #[command(subcommand)]
        command: ResidentCommand,
    },
    Route {
        #[command(subcommand)]
        command: RouteCommand,
    },
    Supervisor(SupervisorArgs),
}

#[derive(Args)]
struct MigrateArgs {
    #[arg(value_enum)]
    direction: Direction,
    #[arg(long)]
    confirm_destroy_state: bool,
}

#[derive(Clone, clap::ValueEnum)]
enum Direction {
    Up,
    Down,
    Status,
}

#[derive(Subcommand)]
enum JobCommand {
    Validate {
        id: Option<String>,
    },
    List,
    Status {
        id: String,
    },
    Run {
        id: String,
        #[arg(long)]
        due_generation: Option<i64>,
    },
    RunDue,
    ResolveUnknown {
        id: String,
        request_id: String,
        #[arg(value_enum)]
        outcome: Resolution,
    },
}

#[derive(Clone, clap::ValueEnum)]
enum Resolution {
    Succeeded,
    Failed,
}

#[derive(Subcommand)]
enum ResidentCommand {
    List,
    Status {
        id: String,
    },
    Reconcile {
        id: Option<String>,
        #[arg(long)]
        force: bool,
    },
    ResolveUnknown {
        id: String,
        request_id: String,
        #[arg(value_enum)]
        outcome: Resolution,
    },
}

#[derive(Subcommand)]
enum RouteCommand {
    Commit {
        source_id: String,
        #[arg(long)]
        explicit_agent: Option<String>,
    },
    Show {
        source_id: String,
    },
    RecordDelivery {
        source_id: String,
        receipt: String,
    },
}

#[derive(Args)]
struct SupervisorArgs {
    #[arg(long, default_value_t = 1_000)]
    poll_ms: u64,
    #[arg(long)]
    once: bool,
}

fn main() -> Result<()> {
    let cli = Cli::parse();
    let database = cli.state.join("control-plane.sqlite3");
    let mut store = Store::open(&database)?;
    if let Command::Migrate(args) = &cli.command {
        match args.direction {
            Direction::Up => store.migrate_up(now_ms()?)?,
            Direction::Down => {
                anyhow::ensure!(
                    args.confirm_destroy_state,
                    "rollback destroys control-plane state; pass --confirm-destroy-state"
                );
                store.migrate_down()?;
            }
            Direction::Status => println!("{}", store.schema_version()?),
        }
        return Ok(());
    }
    let config_path = cli
        .config
        .as_deref()
        .context("--config is required for non-migration commands")?;
    let config = Config::load(config_path)?;
    let mut engine = Engine {
        config: &config,
        store: &mut store,
        state_dir: &cli.state,
    };
    engine.initialize(now_ms()?)?;
    match cli.command {
        Command::Validate => println!("valid"),
        Command::Migrate(_) => unreachable!(),
        Command::Job { command } => run_job_command(command, &mut engine)?,
        Command::Resident { command } => run_resident_command(command, &mut engine)?,
        Command::Route { command } => run_route_command(command, &mut engine)?,
        Command::Supervisor(args) => run_supervisor(args, &mut engine)?,
    }
    Ok(())
}

fn run_job_command(command: JobCommand, engine: &mut Engine<'_>) -> Result<()> {
    match command {
        JobCommand::Validate { id } => {
            if let Some(id) = id {
                engine.config.job(&id)?;
            }
            println!("valid");
        }
        JobCommand::List => print_json(&engine.store.jobs()?)?,
        JobCommand::Status { id } => print_json(&engine.store.job(&id)?)?,
        JobCommand::Run { id, due_generation } => {
            println!("{:?}", engine.run_job(&id, due_generation, now_ms()?)?);
        }
        JobCommand::RunDue => print_json(&engine.run_due(now_ms()?)?)?,
        JobCommand::ResolveUnknown {
            id,
            request_id,
            outcome,
        } => {
            let job = engine.config.job(&id)?;
            engine.store.resolve_job_unknown(
                engine.config,
                job,
                &request_id,
                matches!(outcome, Resolution::Succeeded),
                now_ms()?,
            )?;
        }
    }
    Ok(())
}

fn run_resident_command(command: ResidentCommand, engine: &mut Engine<'_>) -> Result<()> {
    match command {
        ResidentCommand::List => print_json(&engine.store.residents()?)?,
        ResidentCommand::Status { id } => print_json(&engine.store.resident(&id)?)?,
        ResidentCommand::Reconcile { id, force } => {
            if let Some(id) = id {
                println!("{:?}", engine.reconcile_resident(&id, force, now_ms()?)?);
            } else {
                print_json(&engine.reconcile_all(force, now_ms()?)?)?;
            }
        }
        ResidentCommand::ResolveUnknown {
            id,
            request_id,
            outcome,
        } => {
            let resident = engine.config.resident(&id)?;
            engine.store.resolve_resident_unknown(
                engine.config,
                resident,
                &request_id,
                matches!(outcome, Resolution::Succeeded),
                now_ms()?,
            )?;
        }
    }
    Ok(())
}

fn run_route_command(command: RouteCommand, engine: &mut Engine<'_>) -> Result<()> {
    match command {
        RouteCommand::Commit {
            source_id,
            explicit_agent,
        } => print_json(&engine.store.commit_route(
            engine.config,
            &source_id,
            explicit_agent.as_deref(),
            now_ms()?,
        )?)?,
        RouteCommand::Show { source_id } => print_json(&engine.store.route(&source_id)?)?,
        RouteCommand::RecordDelivery { source_id, receipt } => {
            engine.store.record_delivery(&source_id, &receipt)?;
        }
    }
    Ok(())
}

fn run_supervisor(args: SupervisorArgs, engine: &mut Engine<'_>) -> Result<()> {
    loop {
        let now = now_ms()?;
        print_json(&engine.run_due(now)?)?;
        print_json(&engine.reconcile_all(false, now)?)?;
        if args.once {
            return Ok(());
        }
        thread::sleep(Duration::from_millis(args.poll_ms));
    }
}

fn print_json(value: &impl serde::Serialize) -> Result<()> {
    println!("{}", serde_json::to_string(value)?);
    Ok(())
}
