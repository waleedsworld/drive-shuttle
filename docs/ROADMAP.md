# Roadmap

This project is already useful, but there are a few obvious areas to make it easier to maintain and safer to operate.

## Next Technical Steps

### 1. Break the large scripts into modules

The biggest maintainability win would be splitting the current entrypoints into modules such as:

- auth
- checkpoints
- manifest building
- transfer workers
- verification
- reporting
- web API state

## 2. Expand test coverage

Good next tests would cover:

- manifest rebuild behavior
- Google native export handling
- mount-loss and resume behavior in more detail
- uploader checkpoint reuse across reruns

## 3. Improve packaging

- add a proper package layout
- expose console entrypoints
- separate demo assets from core repo code

## 4. Improve the web UIs

- better forms and validation
- clearer explanations of recovery mode
- job history instead of only current state

## 5. More operational tooling

- structured logs
- dry-run modes
- clearer JSON reports for automation
