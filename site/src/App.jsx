import { useEffect, useState } from "react";

const installCards = [
  {
    title: "macOS",
    note: "Uses Homebrew to fill in Git or Python when they are missing, then installs a dedicated `drive-shuttle` launcher.",
    command:
      "curl -fsSL https://raw.githubusercontent.com/waleedsworld/drive-shuttle/main/scripts/install.sh | bash",
  },
  {
    title: "Linux",
    note: "Handles the common package-manager path for apt, dnf, and pacman before creating the local install.",
    command:
      "curl -fsSL https://raw.githubusercontent.com/waleedsworld/drive-shuttle/main/scripts/install.sh | bash",
  },
];

const firstSteps = [
  "drive-shuttle doctor",
  "cp ~/Downloads/client.json ~/.local/share/drive-shuttle/state/client.json",
  "drive-shuttle backup-web",
];

const transferModes = [
  {
    title: "Backup Google Drive to local storage",
    body:
      "Manifest-first backups, binary checksum verification, exported Google-native files, and clean resume behavior after restarts.",
  },
  {
    title: "Upload local folders to Google Drive",
    body:
      "Preserves the directory tree, tracks checkpoint state, and lets you keep reruns isolated under managed Drive folders.",
  },
  {
    title: "Run from the web UI or the CLI",
    body:
      "If you want the easiest path, use the dashboards. If you want automation or precise control, use the unified CLI.",
  },
];

const interfaceCards = [
  {
    title: "Backup dashboard",
    image: "/media/download-ui-demo.gif",
    alt: "Drive Shuttle backup dashboard demo",
    body:
      "Shows manifest progress, verification state, throughput, ETA, and destination-drive status in one place.",
  },
  {
    title: "Upload dashboard",
    image: "/media/upload-ui-idle.png",
    alt: "Drive Shuttle upload dashboard",
    body:
      "Lets you set the source path, destination folder, root-folder behavior, and recovery-folder reruns without memorizing flags.",
  },
  {
    title: "Operator-focused status",
    image: "/media/download-ui-running.png",
    alt: "Drive Shuttle running backup dashboard",
    body:
      "The UI is built around long-running jobs: pause, resume, inspect active files, and notice problems before they become surprises.",
  },
];

const safetyPoints = [
  "Binary downloads land in `.part` files, get verified, and are only then renamed into place.",
  "Backups pause when the destination drive disappears instead of blindly writing to the wrong disk.",
  "Manifest and checkpoint files survive restarts so the next run can continue rather than start over.",
  "The downloader reports source drift when Drive changes during the backup window.",
];

const cliExamples = [
  "drive-shuttle upload -- /path/to/folder --root-folder-name \"Drive Shuttle Uploads\"",
  "drive-shuttle backup -- --destination /Volumes/stuff/bk_stuff",
  "drive-shuttle upload-web",
  "drive-shuttle backup-web",
];

const developerSteps = [
  "python -m py_compile upload_to_drive.py download_from_drive.py upload_web.py download_web.py drive_shuttle_cli.py",
  "python -m unittest discover -s tests",
  "cd site && npm install && npm run build",
];

const REPO_URL = "https://github.com/waleedsworld/drive-shuttle";

function CodeBlock({ children }) {
  return (
    <pre className="code-block">
      <code>{children}</code>
    </pre>
  );
}

function getInitialTheme() {
  if (typeof window === "undefined") return "system";
  const stored = window.localStorage.getItem("drive-shuttle-theme");
  return stored === "light" || stored === "dark" ? stored : "system";
}

function ThemeToggle() {
  const [theme, setTheme] = useState(getInitialTheme);

  useEffect(() => {
    const root = document.documentElement;
    if (theme === "system") {
      root.removeAttribute("data-theme");
      window.localStorage.removeItem("drive-shuttle-theme");
    } else {
      root.setAttribute("data-theme", theme);
      window.localStorage.setItem("drive-shuttle-theme", theme);
    }
  }, [theme]);

  const prefersDark =
    typeof window !== "undefined" &&
    window.matchMedia &&
    window.matchMedia("(prefers-color-scheme: dark)").matches;
  const isDark = theme === "dark" || (theme === "system" && prefersDark);

  return (
    <button
      type="button"
      className="theme-toggle"
      onClick={() => setTheme(isDark ? "light" : "dark")}
      aria-label={isDark ? "Switch to light theme" : "Switch to dark theme"}
      title={isDark ? "Switch to light theme" : "Switch to dark theme"}
    >
      {isDark ? "☀️" : "\u{1F319}"}
    </button>
  );
}

function App() {
  return (
    <div className="page-shell">
      <a className="skip-link" href="#top">
        Skip to content
      </a>
      <header className="topbar">
        <a className="brand" href="#top">
          Drive Shuttle
        </a>
        <div className="topbar-actions">
          <nav className="nav" aria-label="Primary">
            <a href="#install">Install</a>
            <a href="#use">Use it</a>
            <a href="#interfaces">Interfaces</a>
            <a href="#safety">Safety</a>
            <a href="#developers">Developers</a>
            <a href={REPO_URL} target="_blank" rel="noreferrer">
              GitHub
            </a>
          </nav>
          <ThemeToggle />
        </div>
      </header>

      <main id="top" className="layout">
        <section className="intro-grid">
          <div className="intro-copy">
            <h1>Move large Google Drive datasets without starting from zero every time something goes wrong.</h1>
            <p className="lede">
              Drive Shuttle is a resumable upload and backup tool for the annoying real-world cases: slow links,
              sleeping laptops, external drives that disappear mid-run, and transfers that need verification instead of hope.
            </p>
            <p>
              The easiest way to use it is the installer plus the web dashboard. The installer sets up a dedicated launcher and
              a predictable config folder for your OAuth credentials. After that, most people can stay in the UI.
            </p>
            <div className="action-row">
              <a className="button button-primary" href="#install">
                Start with the installer
              </a>
              <a className="button button-secondary" href="https://github.com/waleedsworld/drive-shuttle" target="_blank" rel="noreferrer">
                Browse the code
              </a>
            </div>
          </div>

          <aside className="intro-panel">
            <h2>Try this first</h2>
            <CodeBlock>{firstSteps.join("\n")}</CodeBlock>
            <p className="panel-note">
              The installer creates <code>~/.local/share/drive-shuttle/state</code> for auth files. Put your Google OAuth
              desktop client file there as <code>client.json</code>, then start the dashboard.
            </p>
          </aside>
        </section>

        <section id="install" className="section">
          <div className="section-head">
            <h2>Install the easy way</h2>
            <p>
              We use a bootstrap installer instead of asking people to hand-build a Python environment. On macOS it leans on
              Homebrew for missing dependencies. On Linux it handles the common package-manager path first.
            </p>
          </div>

          <div className="card-grid two-up">
            {installCards.map((card) => (
              <article className="surface-card" key={card.title}>
                <h3>{card.title}</h3>
                <p>{card.note}</p>
                <CodeBlock>{card.command}</CodeBlock>
              </article>
            ))}
          </div>

          <div className="note-row">
            <div className="inline-note">
              The installer clones the repo into <code>~/.local/share/drive-shuttle</code>, creates a virtual environment,
              and installs <code>drive-shuttle</code> into <code>~/.local/bin</code>.
            </div>
            <div className="inline-note">
              Your OAuth client and tokens live in <code>~/.local/share/drive-shuttle/state</code>, so you do not need to run
              the tool from the repo root just to keep auth working.
            </div>
          </div>
        </section>

        <section id="use" className="section">
          <div className="section-head">
            <h2>What it is good at</h2>
            <p>This project is built for transfers that are too big, too slow, or too important for “just rerun it” to be a plan.</p>
          </div>

          <div className="card-grid three-up">
            {transferModes.map((item) => (
              <article className="surface-card" key={item.title}>
                <h3>{item.title}</h3>
                <p>{item.body}</p>
              </article>
            ))}
          </div>

          <div className="two-column">
            <article className="surface-card">
              <h3>Common commands</h3>
              <CodeBlock>{cliExamples.join("\n")}</CodeBlock>
            </article>
            <article className="surface-card">
              <h3>Good default workflow</h3>
              <ol className="number-list">
                <li>Run the installer once.</li>
                <li>Put <code>client.json</code> in the Drive Shuttle config folder.</li>
                <li>Use <code>drive-shuttle doctor</code> to confirm auth files are where the tool expects them.</li>
                <li>Start with <code>drive-shuttle backup-web</code> or <code>drive-shuttle upload-web</code>.</li>
              </ol>
            </article>
          </div>
        </section>

        <section id="interfaces" className="section">
          <div className="section-head">
            <h2>Interfaces</h2>
            <p>The dashboards are the easiest starting point, especially for multi-day transfers that you want to keep an eye on.</p>
          </div>

          <div className="media-grid">
            {interfaceCards.map((card) => (
              <article className="media-card" key={card.title}>
                <img
                  src={card.image}
                  alt={card.alt}
                  loading="lazy"
                  decoding="async"
                />
                <div className="media-copy">
                  <h3>{card.title}</h3>
                  <p>{card.body}</p>
                </div>
              </article>
            ))}
          </div>
        </section>

        <section id="safety" className="section">
          <div className="section-head">
            <h2>Safety model</h2>
            <p>The backup path is intentionally conservative because that is where silent failure is the most expensive.</p>
          </div>

          <div className="two-column">
            <article className="surface-card">
              <h3>Backup example</h3>
              <CodeBlock>{`drive-shuttle backup -- --source-id DRIVE_FOLDER_ID --destination /Volumes/stuff/bk_stuff`}</CodeBlock>
            </article>
            <article className="surface-card">
              <h3>What the downloader protects against</h3>
              <ul className="plain-list">
                {safetyPoints.map((point) => (
                  <li key={point}>{point}</li>
                ))}
              </ul>
            </article>
          </div>
        </section>

        <section id="developers" className="section">
          <div className="section-head">
            <h2>Developers</h2>
            <p>The repo already includes runtime-safety tests, CI, and this Vite site so the open-source surface is easier to work on.</p>
          </div>

          <div className="two-column">
            <article className="surface-card">
              <h3>Checks</h3>
              <CodeBlock>{developerSteps.join("\n")}</CodeBlock>
            </article>
            <article className="surface-card">
              <h3>Project layout</h3>
              <CodeBlock>{`drive_shuttle_cli.py
scripts/install.sh
upload_to_drive.py
download_from_drive.py
upload_web.py
download_web.py
tests/test_runtime_safety.py
site/`}</CodeBlock>
            </article>
          </div>
        </section>
      </main>

      <footer className="site-footer">
        <div className="footer-inner">
          <span>Drive Shuttle — boring, dependable Google Drive transfers. MIT licensed.</span>
          <nav className="footer-links" aria-label="Footer">
            <a href={REPO_URL} target="_blank" rel="noreferrer">
              GitHub
            </a>
            <a href={`${REPO_URL}/blob/main/README.md`} target="_blank" rel="noreferrer">
              Docs
            </a>
            <a href={`${REPO_URL}/blob/main/LICENSE`} target="_blank" rel="noreferrer">
              License
            </a>
          </nav>
        </div>
      </footer>
    </div>
  );
}

export default App;
