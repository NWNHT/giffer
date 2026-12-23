mod cli;
mod convert;
mod media;
mod settings;
mod tui;

fn main() {
    let args: Vec<String> = std::env::args().skip(1).collect();

    let result = if args.first().map(|s| s == "convert").unwrap_or(false) {
        cli::run_convert(&args[1..])
    } else {
        // TUI mode; optional first arg = initial input path
        let initial = args
            .first()
            .filter(|s| !s.starts_with('-'))
            .cloned();
        tui::run(initial)
    };

    if let Err(e) = result {
        eprintln!("error: {e:#}");
        std::process::exit(1);
    }
}
