# 能力 skill：识别、复用优先、生成与实测（`/ahac capabilities`）

目标：为项目识别 build / run / debug / test 四类能力，优先复用已有 skill，缺失才生成项目能力 skill，并用真实执行证据区分 verified / inferred。Claude Code 用 `/ahac:capabilities` 触发；Codex 等读取 `AGENTS.md` 的 agent 由用户指示直接运行 `python .harness/scripts/ahac.py capabilities [--verify]`，识别与实测逻辑一致。

## 1. 识别（不臆造命令）

`detect_capabilities` 按**优先级从高到低**依次探测，每类最多保留首个（优先级最高）候选，无线索的类型直接跳过：

**优先级顺序**：项目脚本 → README 命令 → Node（package.json）→ Makefile → Python 清单 → CMake（兜底）→ Rust → Go → .NET → Java。因此仅在项目没有任何脚本/README 线索时，CMake 项目才会退化为通用的 `cmake -S . -B build && cmake --build build`。

### 1.1 项目脚本（最高优先）

- 扫描位置：项目根文件；`build/` 目录（以及 `build_*/`、`build-*/` 变体）；`scripts/`；`tools/`。后三类目录递归最多 2 层，跳过隐藏文件/目录、`node_modules`、`venv`、`__pycache__`、`site-packages` 等。
- 扩展名：`.sh`、`.bat`、`.cmd`、`.ps1`、`.py`（大小写不敏感）。
- 分类按文件名主干的**分隔符/驼峰 token**（中文按子串）：
  - `build`/`compile`/构建/编译 → build
  - `run`/`start`/`serve`/运行/启动 → run
  - `test`/`tests`/`pytest`/`unittest`/测试 → test
  - `debug`/调试 → debug
  - 同一主干命中多类时按 test > debug > build > run 归类（如 `run_tests.sh` → test）；`greatest.py`、`rebuild.sh`、`template.sh` 这类子串不算命中。
- 候选顺序：根文件 → `build/` → `build_*` → `scripts/` → `tools/`；同目录内先浅层、再按当前平台偏好的后缀（Windows：bat/cmd/ps1/py/sh；Linux：sh/py/bat/cmd/ps1）、再按路径排序。每类取首个命中。
- 命令生成（cwd=项目根、`shell=True` 可执行）：`.sh` → `bash <relpath>`；`.py` → `python <relpath>`；`.ps1` → `powershell -ExecutionPolicy Bypass -File <relpath>`；`.bat`/`.cmd` → **`.\` 前缀 + 反斜杠嵌套路径**（如根 `build_win.bat` → `.\build_win.bat`，嵌套 `build/build.bat` → `.\build\build.bat`，保证 Windows 在 `NoDefaultCurrentDirectoryInExePath=1` 下也能找到当前目录脚本）。
- 来源 `project script <relpath>`，置信度 `high`。
- **平台标记与变体**：按文件名主干 token 识别平台——`win|windows|win32|msvc|vs` → `windows`；`linux|ubuntu|uos|kylin` → `linux`；`mac|macos|osx|darwin` → `macos`；无标记 → `any`。同一能力类型存在多个平台标记脚本（如 `build_win.bat` + `build_linux.sh`）时，候选带 `platforms` 变体列表（每个变体 `{platform, command, source, confidence, status, evidence, notes}`，初始 `status: untested`），顶层 `command` 取当前主机变体（或首个），`source` 列出全部脚本；单平台标记脚本的 `platforms` 仅含该平台；平台无关脚本为单一 `any` 变体。顶部命令仍然只是"已识别"，不代表各端已实测。

### 1.2 README 命令（次高优先）

- 读取项目根 `README.md` / `README.rst` / `README` / `README.txt`（及其他 `readme.*`，前 100KB）。
- 提取候选命令：围栏代码块（`` ``` `` / `~~~`）内逐行、行首 `$ ` 提示行（去掉 `$ `）、正文行内反引号内容。
- 识别模式（允许 `cd <dir> && <cmd>` 组合前缀，保留整行作为命令）：
  - **build**：`cmake -S/-B/--build/-G ...`（如 `cmake -S . -B out && cmake --build out`）、`make`、`ninja`、`meson compile`、`npm run build|compile`、`yarn build`、`pnpm build`、`cargo build`、`go build`、`dotnet build`、`mvn package|install|compile`、`./gradlew build`、`gradle build`、`bash build.sh`、`./build.sh`、`build.bat`、`python build.py` 等。
  - **test**：`pytest`、`python -m pytest`、`npm test|run test`、`yarn/pnpm test`、`cargo test`、`go test`、`ctest ...`、`make test`、`dotnet test`、`mvn test`、`./gradlew test`、`gradle test`、`bash test.sh`、`./test.sh`、`tox`、`jest`、`vitest`。
  - **run**：`npm start`、`npm run start|dev|serve`、`yarn start|dev`、`pnpm dev`、`dotnet run`、`cargo run`、`go run`、`java -jar`、`python main.py|app.py|run.py|server.py`、`flask run`、`uvicorn`、`./run.sh`、`bash run.sh`、`./start.sh`、`make run`、`electron .`。
  - **debug**：`npm run debug`、`gdb`、`lldb`、`./debug.sh`、`bash debug.sh`、`python -m pdb`。
- 拒绝 `#`/`//`/`<!--`/`>` 开头的注释行与普通描述行（命令须锚定在行首）；`.sh/.py/.ps1` 需带 `./`、`bash`、`python` 等前缀，`build.bat` 这类可裸写。
- 每类取首个命中，来源为实际 README 文件名（如 `README.md`），置信度 `high`；已有更高优先级候选的类型不覆盖。

### 1.3 清单推断

- **Node**：`package.json` 的 `scripts`（`build`/`compile` → build；`start`/`run`/`dev`/`serve` → run；`debug` 或与 run 不同的 `dev` → debug；`test` → test）。
- **Makefile**：目标 `build`/`compile`、`run`/`start`/`dev`/`serve`、`debug`、`test`。
- **Python**：`pyproject.toml`/`setup.py` 等为清单信号；`pyproject.toml` → `python -m build`，`setup.py` → `python setup.py build`；pytest 线索（清单或 `conftest.py`，否则发现 `test_*.py`/`*_test.py`）→ `python -m pytest`；入口 `main.py`/`app.py` → `python main.py` + `python -m pdb main.py`，或 `<pkg>/__main__.py` → `python -m <pkg>`（仅 run）。
- **CMake**（兜底：仅在项目脚本/README 未给出对应类型时生效）：`CMakePresets.json` 的 buildPresets/configurePresets 优先，否则 `cmake -S . -B build && cmake --build build`；仅当 `enable_testing`/`add_test`/`include(CTest)` 强线索才给 `ctest --test-dir <build_dir>`；`add_executable` 给 `gdb <build_dir>/<target>`（low）**仅 POSIX 主机**（Windows/VS2019 无 gdb，不生成该 debug 候选）。
- **Rust**：`Cargo.toml` → `cargo build` / `cargo test`；有 `src/main.rs`、`[[bin]]` 或 `src/bin/` → `cargo run`。
- **Go**：`go.mod` → `go build ./...` / `go test ./...`；根目录有 `package main` → `go run .`。
- **.NET**：`*.csproj`/`*.sln` → `dotnet build`；`OutputType Exe|WinExe` → `dotnet run`；测试线索 → `dotnet test`。
- **Java**：`pom.xml` → `mvn package` / `mvn test`；Gradle → `./gradlew`（有 wrapper）或 `gradle` 的 `build`/`test`。

`confidence` 为 `high`/`low`（线索明确度）。**不编造无线索命令**：例如库项目无入口不给 run，无调试线索不给 debug。

## 2. 复用优先匹配规则

扫描项目 `.claude/skills/*/SKILL.md` 与全局 `~/.claude/skills/*/SKILL.md`（可用环境变量 `AHAC_HOME` 覆盖全局 home，测试用）：

1. 跳过 ahac 生成的 skill（文件头含 `<!-- ahac:generated -->`），避免跨项目误复用。
2. 判定 skill 归属的能力类型：frontmatter 显式 `kind`（build/run/debug/test）或 `tags`/`tag` 优先，其次从 **skill 名称** 的显式 token 识别（test/pytest/jest → test；debug → debug；build/compile → build；run/start/serve/dev → run；中文 构建/编译/运行/启动/调试/测试；按 test > debug > build > run 优先级取主类型）。仅 description 里的泛化词不算。
3. **技术栈相关性**：skill 文本（名称 + 描述 + 头部）必须提到本项目识别出的技术栈关键词（node: npm/node/javascript/typescript；python: python/pytest/pyproject；cmake；rust: cargo/rust；go: golang/go；dotnet: dotnet/c#；java: maven/gradle/java），否则不复用（避免无关全局 skill 劫持）。项目 skill 优先于全局；同一 skill 只复用一次。
4. 命中则 manifest 标 `status: reused`、`path` 指向已有 skill、`verified: unknown`，**不重复生成**；只补缺失类型。

## 3. 生成（缺才生成）

缺失类型生成 `.claude/skills/<kind>-<slug>/SKILL.md`：

- `<slug>` 为项目目录名规范化（非字母数字转 `-`、小写、≤40 字符，缺省 `proj`）。
- 文件带 `<!-- ahac:generated -->` 标记（template `templates/capability-skill.md`），frontmatter `name` + `description`，正文七段：
  `适用场景` / `前置条件` / `命令`（可复制命令 + 项目根 + 识别来源）/ `产物与日志位置` / `常见错误` / `验证方式` / `来源与状态`（状态行与证据 id/无实测）。
- 已存在的同名非 ahac 文件**不覆盖**；重跑幂等，不重复生成、不覆盖复用 skill。

## 4. 实测与 manifest

```bash
python .harness/scripts/ahac.py capabilities [--verify] [--json]
```

- 不传 `--verify`：只重建/更新 `.harness/capability-manifest.json` 与生成 skill；若候选命令未变且旧条目已有 verified 状态，保留其 `verified`/`evidence`/`verified_at`/`notes`。
- `--verify`：对 manifest 中**当前主机**（或 `any`）的变体命令真实执行（cwd=项目根、shell、超时 60s），结果落证据 `.harness/ledger/evidence/<id>/record.json`（记录带 `platform`/`platform_raw`）：
  - **执行健壮性**：stdin 固定为 `DEVNULL`（交互式命令如 gdb 不会挂起等待输入）；超时杀整棵进程树（POSIX 杀进程组、Windows `taskkill /F /T` 后兜底 kill），记录 `exit_code: null` 与 `error: "timeout after Ns"`；
  - exit 0 → 该变体 `verified: verified`，附证据 id，`notes: 实测通过`；
  - 失败/异常/超时 → 该变体 `inferred`，`notes` 明确保留失败原因（`异常: timeout/exception`、`exit=<code>`、stderr/stdout 首行），附失败证据 id，原因不会被吞掉；
  - 无命令 → `verified: unknown`。
  - **跨平台变体**：只执行 `platform` 为 `any` 或当前主机的变体；其它平台变体保持 `status: untested`、`evidence: null`、`notes: 需在 <platform> 实机/CI 实测`，绝不标 verified。
  - 条目汇总：全部变体实测通过 → `verified: verified`；当前主机已通过但另有平台未实测 → `verified: partial`，`notes` 写明 `当前主机 <host> 已实测；<other> 端未实测，需在对应平台/CI 构建并各自留证据`；当前主机失败/超时 → `inferred` 并在 `notes` 保留失败原因（同时注明未实测端）。
  - 生成的 skill 会同步更新「来源与状态 / 证据」行（`partial` 时状态行写明未实测端）。
- `capability-manifest.json` 形状：`{"v":1,"skills":[{kind,name,path,status,command,verified,evidence,source,verified_at,notes,platforms:[{platform,command,source,confidence,status,evidence,notes}]}]}`；`status` ∈ `reused|generated`，`verified` ∈ `verified|inferred|unknown|partial`。旧 manifest 条目无 `platforms` 时按单一 `any` 变体兼容处理。
- 默认中文表格输出：类型 | 名称 | 状态 | 验证 | 证据 | 平台 | 命令；平台列形如 `platforms: windows=verified(<证据id>), linux=untested(需实机/CI)`。任一能力类型含 ≥2 个平台变体或条目为 `partial` 时，输出末尾必须带警告：`跨平台：仅实测当前主机，另一端必须在对应平台实机/CI 验证并留证据；未实测端不得把待办标 completed`；`--json` 输出完整 manifest。
- `setup` 检测到跨平台脚本对时在结果 `cross_platform_note` 与 CLI 摘要输出提示：`检测到跨平台脚本（build: windows=build_win.bat, linux=build_linux.sh）：capabilities --verify 只实测当前主机；另一端需在对应平台实机/CI 验证并留证据，未实测请勿将待办标 completed`。

**不做假**：`verified` 只能来自真实执行 exit 0 的证据；未实测一律 `inferred`（或 reused 的 `unknown`）并显式注明。**跨平台需求必须两端各自实测**：清单/技能里列出两端命令只说明「已识别」，不等于「已实测」；当前主机 `--verify` 只证明当前主机，另一端必须在对应平台实机/CI 构建并各自留持久证据（证据 record 带 `platform`），未实测端不得把待办标 `completed`。后续真实成功使用/issue 验证通过可升级为 `verified`（协议层手工引用证据，或重跑 `--verify`）。
