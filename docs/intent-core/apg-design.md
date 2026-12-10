## 1. 背景与动机

### 1.1 从模型工程到意图工程

AI技术发展经历范式转换。早期阶段（2020-2024）聚焦模型能力提升，基础模型智能水平呈指数级增长。当模型能力跨越实用性阈值后，研究重心转向工程化问题：如何系统化地组织、调度和应用这些智能能力解决实际问题。

技术演进呈现三个阶段：模型工程（Model Engineering）关注基础能力构建，Agent工程（Agent Engineering）关注智能体系统设计，意图工程（Intent Engineering）关注高层次意图的表达与执行。

### 1.2 线性执行模型的局限

主流AI Agent系统采用基于任务列表（Todo List）的线性执行模型。该模型继承传统命令式编程的顺序执行特征：任务被分解为有序子任务序列，系统按预定顺序逐一执行。这种执行模型形式上类似汇编语言的指令序列——精确控制、严格顺序、显式状态管理。

```mermaid
graph TD
    A[复杂任务] --> B[线性分解]
    B --> C[Todo Item 1]
    C --> D[Todo Item 2]
    D --> E[Todo Item 3]
    E --> F[顺序执行]
    F --> G[结果汇总]

    style A fill:#ffcdd2
    style G fill:#ffcdd2
```

该模型的根本缺陷在于对执行路径的确定性假设。线性模型假定任务执行路径预先可知且固定，然而真实的智能行为本质上是非线性的：专家在问题求解过程中会进行试探、遭遇失败、执行回溯，并基于中间结果动态调整策略。从形式语义角度看，任务列表中的子任务本质上是传递给底层模型执行的指令序列，只是这些指令使用自然语言而非机器码表达。这种单向、不可回溯的执行流限制了系统的适应性和鲁棒性。

### 1.3 结构化中间表示的需求

当前AI Agent开发主要采用非结构化自然语言驱动（Unstructured Natural Language Driven）模式：开发者通过自然语言描述任务意图，由大语言模型理解语义并生成执行计划。该模式在处理简单、单步骤任务时表现良好，但在面对复杂多阶段攻击链时暴露出系统性问题：

- **执行不确定性**（Execution Nondeterminism）：相同自然语言描述可能导致完全不同的执行轨迹，缺乏可重复性保证
- **知识复用困难**（Knowledge Reusability）：专家攻击经验以非结构化形式存在，难以标准化、版本化和跨场景迁移
- **可调试性不足**（Limited Debuggability）：执行失败时难以定位根因，无法判断是意图表达歧义、模型理解偏差还是具体执行环节错误

解决这些问题需要设计结构化中间表示（Structured Intermediate Representation, SIR）。这种表示需要将专家的"意图-行动"映射关系显式编码为图结构，使决策过程可追溯，同时支持条件分支、循环回溯、异常处理等非线性控制流语义。更重要的是，决策条件应使用自然语言表达，为AI判断提供语义空间而非硬编码规则，从而在保持结构化的同时保留AI的灵活性。此外，这种表示还需支持专家经验的模块化封装、版本管理和演化优化，实现知识的可组合性与可复用性。

**Agent Pattern Graph（APG）**正是这样一种中间表示——融合传统控制流图的结构化特征与大语言模型的语义理解能力，为AI时代的攻击模式表达提供形式化基础。

## 2. Agent Pattern Graph设计

### 2.1 从控制流图到APG

#### 2.1.1 传统CFG与APG的演进

传统编译器中，控制流图（CFG）是基础而强大的概念。它将程序执行流程表示为图结构——节点是基本块（顺序执行的指令序列），边是控制流跳转（条件分支、循环、函数调用）。CFG基于确定性执行假设：给定相同输入和状态，程序总是沿相同路径执行，产生相同输出。这种确定性使得编译器能够进行各种优化：常数折叠、死代码消除、循环变换、寄存器分配等。

AI时代，大语言模型带来全新可能性：同样的任务描述，AI可根据上下文选择不同但都有效的执行策略；复杂的专家判断可通过自然语言表达而非算法实现；全局意图可被理解和维护，而不局限于局部变量和栈帧。APG正是在这个背景下，从CFG演进而来的新型控制流表示。

#### 2.1.2 形式化定义与设计原则

APG（Attack Pattern Graph）的核心设计目标是将领域专家的隐性知识（tacit knowledge）显性化为可计算的图结构。传统编程将算法过程编码为指令序列，APG将专家的决策模式编码为状态-转移图：图中的节点对应特定情境下的原子操作（atomic actions），边对应基于情境评估的转移条件（transition conditions）。

这种设计在语义层面重新定义了控制流图的含义。传统CFG的边表示确定性跳转（基于布尔谓词的分支），APG的边表示基于自然语言表达的决策逻辑，由AI模型在运行时解释执行。这种混合语义使APG既具有图结构的可分析性，又保持自然语言的表达灵活性。

**与传统攻击建模的核心差异**

|          |                                    |              |                |
| -------- | ---------------------------------- | ------------ | -------------- |
| 维度       | Attack Trees / Kill Chain / ATT&CK | PTES / OWASP | APG            |
| **设计目的** | 威胁分析 / 知识分类                        | 测试规范         | AI可执行          |
| **核心受众** | 人类专家                               | 人类测试者        | AI Agent       |
| **表达方式** | 树/阶段/矩阵/文档                         | 检查清单/指南      | 可执行流图          |
| **知识类型** | 描述性（"是什么"）                         | 规范性（"应该做什么"） | 程序性（"怎么做+何时做"） |
| **执行语义** | 非可执行（需人类解释）                        | 非可执行（需人类实施）  | Runtime直接执行    |

传统方法是给人类专家看的知识表示——描述攻击是什么、应该测试什么，但需要人类理解后转化为行动。APG是给AI Agent执行的可操作规格——不仅描述"做什么"（节点），更编码"在什么情况下做"（边条件），将专家决策逻辑显式化为图结构，让AI无需人类中介即可执行。

#### 2.1.3 案例：企业红队渗透测试

为更好理解APG的设计和执行，我们引入一个贯穿全文的案例：企业红队渗透测试。这个场景代表典型的攻击链全流程，从外网信息收集到内网横向移动，最终获取集权设备控制权。下图展示完整的APG：

```mermaid
graph TB
    Start[意图节点：企业红队渗透测试] --> SubdomainEnum[操作节点：子域名枚举<br/>subfinder收集目标所有子域名<br/>DNS解析验证存活]

    SubdomainEnum --> PortScan[操作节点：端口扫描与指纹识别<br/>gogo扫描开放端口<br/>识别服务类型和版本]

    PortScan --> VulnDetect[操作节点：漏洞探测<br/>nuclei探测已知nday<br/>识别潜在攻击面]

    VulnDetect --> CheckVuln{校验节点：漏洞评估}

    CheckVuln -->|发现RCE漏洞| ExploitRCE[操作节点：利用RCE漏洞<br/>验证漏洞可用性<br/>准备payload]
    CheckVuln -->|未发现可利用漏洞| DeepRecon[操作节点：深度信息收集<br/>目录爆破/JS文件分析<br/>GitHub泄露搜索]

    DeepRecon --> CheckVuln

    ExploitRCE --> DeployImplant[操作节点：部署C2 Implant<br/>生成malefic客户端<br/>建立持久连接]

    DeployImplant --> CheckFoothold{校验节点：立足点验证}

    CheckFoothold -->|成功建立| InternalRecon[操作节点：内网信息收集<br/>网络拓扑扫描<br/>主机存活探测<br/>服务指纹识别]
    CheckFoothold -->|失败或被检测| TryAlternative[操作节点：尝试备选方案<br/>更换payload类型<br/>调整通信协议]

    TryAlternative --> DeployImplant

    InternalRecon --> InternalScan[操作节点：内网漏洞扫描<br/>未授权接口探测<br/>nday漏洞验证<br/>敏感配置收集]

    InternalScan --> CheckCred{校验节点：通用凭证检查}

    CheckCred -->|发现通用凭证| PrivEscalate[操作节点：凭证利用<br/>尝试登录集权设备<br/>横向移动]
    CheckCred -->|未发现| ExploitInternal[操作节点：利用内网漏洞<br/>提权/横向移动<br/>获取更多访问权限]

    ExploitInternal --> CheckCred

    PrivEscalate --> CheckPrivilege{校验节点：集权设备权限验证}

    CheckPrivilege -->|成功控制| PostExploit[操作节点：后渗透<br/>收集敏感数据<br/>分析攻击路径<br/>清理痕迹]
    CheckPrivilege -->|失败| InternalScan

    PostExploit --> Success[结果节点：生成渗透测试报告<br/>攻击链路图<br/>漏洞详情<br/>修复建议]

    style Start fill:#e3f2fd
    style CheckVuln fill:#fff3e0
    style CheckFoothold fill:#fff3e0
    style CheckCred fill:#fff3e0
    style CheckPrivilege fill:#fff3e0
    style Success fill:#c8e6c9
    style DeepRecon fill:#ffcdd2
```

该APG编码了红队专家的攻击经验。每个节点的输出作为下一个节点的输入，通过全局上下文树自然传递。Runtime在执行时动态编译这些自然语言为具体的AI指令，配合全局上下文实现专家级的攻击决策。这个案例将贯穿后续所有章节，展示APG的设计、执行和优化。

### 2.2 核心组件

#### 2.2.1 节点（Node）：计算单元的语义定义

形式化定义：APG节点是三元组 `N = (T, P, C)`，其中：
- `T` 为节点类型（intent | operation | validation | result）
- `P` 为prompt模板，定义该节点的执行语义
- `C` 为上下文依赖，声明执行所需的前置信息

与传统程序中的精确指令不同，APG节点封装的是专家行为模式而非算法步骤。专家知识的本质是情境化的行动方案（situated action）——面对特定服务类型，专家不执行抽象的"扫描"算法，而是直接调用领域工具（如"使用gogo扫描常用端口并识别服务版本"）。APG通过prompt模板将这种隐性的操作习惯（operational routines）显性化。

节点的计算语义是 `prompt × context → output`：每个节点接收全局上下文作为输入，通过特定prompt模板调用底层AI能力生成结构化输出。输出不仅包含执行结果，还包含路径选择建议和质量评估元数据，这些信息更新全局上下文并影响后续节点的执行决策。

APG定义四种节点类型，构成分层的执行语义：

- **意图节点**（Intent Node）：图的唯一入口点，定义任务的初始状态和目标约束。形式上对应于函数调用的参数传递和作用域初始化
- **操作节点**（Operation Node）：执行具体操作的计算单元。通过prompt + few-shot示例编码专家的操作范式
- **校验节点**（Validation Node）：执行结果验证和路径选择的决策点。类似于条件分支的谓词评估，但使用自然语言表达判断标准
- **结果节点**（Result Node）：图的唯一正常出口，对应于函数返回。只有任务成功完成时才能到达该节点

异常情况（路径不匹配、执行失败）不通过结果节点返回，而是触发异常机制（详见2.2.4节）。这种设计确保了清晰的执行语义：结果节点到达表示成功，异常触发表示需要策略调整或人工干预。

#### 2.2.2 边（Edge）：转移条件的混合语义

边定义了APG的控制流拓扑。形式化定义：边是二元组 `E = (φ, v)`，其中：
- `φ` 为转移条件（transition condition），使用自然语言表达
- `v` 为可选的验证函数（validation function），用于强约束检查

与传统CFG基于布尔谓词的确定性跳转不同，APG的边实现了混合语义的转移机制。边条件的主要部分采用自然语言表达（如"如果响应中出现数据库错误信息"），这种表达方式贴近专家的认知模式，为AI模型提供了语义判断空间。同时，对于关键硬性约束（如"目标主机必须响应ICMP"），可通过可选的验证函数进行程序化检查，确保路径可达性。

边的执行语义是编译时融合：边本身不作为独立的执行步骤，而是在节点执行时被编译到prompt中。具体而言，当Runtime执行节点N时，会收集从N出发的所有边 `{E₁, E₂, ..., Eₖ}`，将其条件 `{φ₁, φ₂, ..., φₖ}` 作为"下游路径选项"嵌入到N的执行prompt中。AI模型在完成节点操作的同时，基于执行结果和上下文选择匹配的转移条件。这种设计避免了传统"执行-判断-跳转"的三阶段分离，实现了决策与执行的语义融合。

边条件的混合验证机制在灵活性与可靠性间取得平衡：自然语言条件提供适应性判断能力，程序化验证函数确保关键约束的强制执行。

#### 2.2.3 SubGraph：组合语义与模块化封装

SubGraph是APG的基本组合单元，由节点集和边集构成的连通子图。形式化定义：`SG = (N, E, n_entry, n_exit)`，其中：
- `N` 为节点集合
- `E` 为边集合
- `n_entry` 为唯一的意图节点（入口）
- `n_exit` 为结果节点集合（可能多个出口）

SubGraph的设计受函数式编程中组合子（combinator）理念启发，实现了专家经验的模块化封装。在认知科学中，专家的问题求解依赖于程序性记忆（procedural memory）和图式激活（schema activation）——面对特定情境，专家快速激活对应的行动序列。SubGraph通过图结构将这种"情境→行动序列"的映射关系显性化。

SubGraph将隐性的专家知识（tacit knowledge）转换为外显的、可计算的图结构，实现三个关键特性。首先是可执行性（Executability），即可直接由Runtime解释执行；其次是可传承性（Transferability），即可通过图文件传递完整的决策逻辑；最后是可演化性（Evolvability），即支持版本管理和渐进式优化。

SubGraph设计遵循严格的结构约束。单一入口约束确保意图节点是SubGraph的唯一入口点，保证子图是有向无环图（DAG）且具有明确的初始化语义。控制流封装要求所有外部输入（用户prompt、参数配置、策略调整）必须通过意图节点注入，内部节点不允许直接的人机交互，这保证了SubGraph的执行独立性。组合封闭性允许SubGraph可通过意图节点相互连接形成更大的复合图，但每个子图保持独立的执行语义。

多个SubGraph的意图节点连接关系构成攻击意向图（Attack Intent Graph），表示某专业领域的完整知识拓扑。这种分层组合机制类似于软件工程中的模块化设计——每个SubGraph是具有明确接口的黑盒，内部实现可独立演化而不影响其他模块。

#### 2.2.4 Exception：异常处理机制

SubGraph执行语义基于边条件匹配：节点执行后，Runtime根据输出选择满足条件的出边进行状态转移。APG定义四种执行状态：

**Return（正常返回）**

唯一的成功路径，只能由结果节点产生。表示SubGraph完成预定目标。

**Raise（可控异常）**

可预期的执行异常，触发条件包括：
- **路径穷尽**：节点执行成功但输出不满足任何边条件
- **早退条件**：触发预定义的早退prompt（检测到防御系统、超出授权范围等）
- **策略调整**：当前策略无效但存在备选方案

Raise携带执行摘要、路径评估、不匹配原因等信息，用于恢复决策。

**Error（系统异常）**

系统级可恢复异常，由Runtime或底层组件抛出：
- 工具执行失败（网络超时、权限不足、工具崩溃）
- 上下文管理错误（加载/序列化失败、存储不足）
- AI调用失败（API超时、速率限制、格式错误）
- 资源限制（内存溢出、ENV容器异常）

Error包含错误类别、信息、重试次数等，支持自动重试和降级。

**Panic（不可恢复异常）**

严重系统故障，必须立即终止：
- APG定义错误（死循环、依赖缺失、schema冲突）
- Runtime内部错误（图遍历错误、编译器bug、状态机损坏）
- 安全边界违反（Guardrail拦截危险操作）
- 关键资源失效（AI模型不可用、ENV彻底崩溃）

Panic触发时，Runtime序列化执行状态、调用清理钩子、生成诊断报告后终止。

**分层处理策略**

**Raise处理**（渐进式恢复）：
1. **局部回溯**：回到最近的校验节点重新评估
2. **路径搜索**：调用`find_alternative_path`寻找备选路径
3. **动态图扩展**：添加新分支扩展APG覆盖范围
4. **人工干预**：回退到意图节点请求专家调整

**Error处理**（重试+降级）：
1. **自动重试**：根据错误类型重试（如网络超时）
2. **工具降级**：切换备选工具或简化实现
3. **部分执行**：跳过非关键步骤继续主路径
4. **提升为Raise**：持续失败则转为路径搜索

**Panic处理**：立即终止，生成诊断报告，无恢复策略。

### 2.3 Runtime：APG的执行引擎

#### 2.3.1 Runtime架构与执行模型

**与现有AI渗透测试工具的架构对比**

|   |   |   |   |   |
|---|---|---|---|---|
|维度|HexStrike-AI|CAI|Strix|APG Runtime|
|**架构模式**|工具集成|Planner-Executor|多专业Agent|图解释器|
|**执行模式**|LLM自主调用工具|线性任务列表|Agent调度|图遍历+动态编译|
|**上下文管理**|全局工具可见|Planner/Executor隔离|Agent间消息传递|结构化上下文树|
|**专家知识编码**|隐式于模型|Planner提示词|Agent提示词|APG图结构|
|**适应性机制**|模型隐式推理|重新规划（高开销）|协调协议|异常驱动回溯+图扩展|

现有工具的根本局限在于缺乏显式的专家决策逻辑编码：HexStrike-AI依赖模型的隐式推理能力，CAI将专家知识嵌入在Planner的提示词中，Strix将知识分散在多个Agent的提示词中。这些方法在简单场景（单一网站测试、CTF题目）下可行，但面对真实世界的复杂攻击链时缺乏系统性和可控性。

**Runtime的设计定位**

APG作为静态图结构定义了专家经验的执行流程，但不能直接在AI模型上运行。Runtime是APG的解释器（interpreter）和执行引擎（execution engine），在APG图定义与底层AI能力之间扮演中间层角色。其核心职责包括图遍历（Graph Traversal），维护当前执行状态，根据节点输出和边条件决定下一步转移；Prompt编译（Prompt Compilation），将节点定义和上下文编译为可执行的AI提示；上下文管理（Context Management），维护全局执行上下文，确保跨节点的信息连续性；工具调度（Tool Orchestration），管理工具生态，按需注入工具能力。

```mermaid
graph TB
    subgraph "意图层"
        APG[APG图定义<br/>YAML/DSL<br/>描述专家经验]
    end

    subgraph "执行层"
        Runtime[Runtime执行引擎<br/>图遍历 + Prompt编译 + 上下文管理]
    end

    subgraph "能力层"
        Agent[通用Agent工程<br/>pydantic ai / Claude Code<br/>AI基础能力]
        LLM[大语言模型]
    end

    APG --> Runtime
    Runtime --> Agent
    Agent --> LLM

    style APG fill:#e3f2fd
    style Runtime fill:#fff3e0
    style Agent fill:#e8f5e8
    style LLM fill:#fce4ec
```

**技术栈选择的设计考量**

Runtime实现采用轻量级AI基础库（如pydantic-ai）而非高级Agent框架（如LangChain、LlamaIndex）。这一选择基于APG执行语义的特殊性——混合语义（结构化图遍历+自然语言决策）需要精确的执行控制，而高级框架的抽象层可能成为限制。具体而言，APG需要在特定的图遍历节点触发prompt编译，而非框架预定义的生命周期；需要定制化的全局上下文树管理，这与通用框架的上下文模型不兼容。此外，轻量级基础库可以最小化依赖，减少框架抽象层的开销，直接控制底层AI调用的时机和方式，确保执行语义的精确实现。

#### 2.3.2 DSL Parser：形式化语法定义

APG的图结构通过三元组 `(N_source, E_condition, N_target)` 表达节点间的有向关系。为实现工程可行性与人类可读性的平衡，我们选择YAML作为APG的领域特定语言（Domain-Specific Language, DSL）。YAML具备人类可读性（声明式语法，易于理解和编辑）、结构完整性（原生支持嵌套数据结构，能够完整表达图的拓扑关系）、工具链成熟（无需额外的解析器开发，可直接使用标准YAML解析库）、轻量级存储（文本格式，无需数据库依赖，支持版本控制）等优势。

APG DSL的语法设计遵循**最小完备原则**（Minimally Complete）：

**节点定义语法**：

```
- id: <string>                      # 唯一标识符
  type: intent|operation|validation|result  # 节点类型
  name: <string>                    # 可读名称
  prompt: <multiline-string>        # 提示模板
  tools: [<tool-id>, ...]           # 可调用工具列表（可选）
  output_schema: <json-schema>      # 输出结构约束（可选）
```

**边定义语法**：

```
- from: <node-id>                   # 源节点ID
  to: <node-id>                     # 目标节点ID
  condition: <natural-language>     # 转移条件（自然语言表达）
```

边条件使用自然语言表达（而非布尔表达式），在Runtime执行时动态编译到prompt中，由AI模型基于上下文进行语义判断。

回到我们的企业红队渗透测试案例，完整的APG YAML表示如下（核心节点版本）：

```
# 企业红队渗透测试APG
name: "enterprise_redteam_pentest"
description: "从外网到内网的完整红队攻击链"

nodes:
  - id: start
    type: intent
    name: "企业红队渗透测试"
    prompt: |
      你是资深红队专家，目标：{target_domain}
      任务：从外网突破到控制集权设备，记录完整攻击路径

  - id: subdomain_enum
    type: operation
    name: "子域名枚举"
    prompt: |
      对目标域名 {target_domain} 进行子域名枚举：
      1. 使用subfinder收集所有子域名
      2. 通过DNS解析验证子域名存活性
      3. 识别CDN和真实IP
      输出：存活子域名列表及对应IP
    tools: ["subfinder", "dnsx"]

  - id: port_scan
    type: operation
    name: "端口扫描与指纹识别"
    prompt: |
      对存活子域名 {subdomains} 进行端口扫描：
      1. 使用gogo快速扫描常用端口
      2. 识别服务类型和版本（HTTP/SSH/DB/中间件）
      3. 提取服务banner信息
      重点关注：Web服务（80/443/8080）、数据库、中间件
    tools: ["gogo"]

  - id: vuln_detect
    type: operation
    name: "漏洞探测"
    prompt: |
      基于识别的服务指纹 {services} 进行漏洞探测：
      1. 使用nuclei探测已知nday漏洞
      2. 根据服务版本匹配CVE
      3. 识别潜在攻击面（接口、参数、功能点）
    tools: ["nuclei"]

  - id: check_vuln
    type: validation
    name: "漏洞评估"
    prompt: |
      分析探测结果 {vuln_scan_result}：
      - 是否发现RCE类型漏洞（命令注入、反序列化、模板注入）
      - 漏洞的可利用性和影响范围
      基于评估决定攻击策略

  - id: exploit_rce
    type: operation
    name: "利用RCE漏洞"
    prompt: |
      利用发现的RCE漏洞 {rce_vuln}：
      1. 验证漏洞可用性（发送测试payload）
      2. 识别目标OS和环境
      3. 准备合适的exploit payload
    tools: ["nuclei", "custom_exploit"]

  - id: deploy_implant
    type: operation
    name: "部署C2 Implant"
    prompt: |
      在目标主机部署持久化控制：
      1. 生成malefic客户端（根据OS选择版本）
      2. 通过RCE下发implant
      3. 建立C2连接并验证
    tools: ["malefic", "malice-network"]

  - id: check_foothold
    type: validation
    name: "立足点验证"
    prompt: |
      验证C2 session状态：
      - 连接是否稳定
      - 是否被检测/隔离
      - 当前权限级别

  - id: internal_scan
    type: operation
    name: "内网漏洞扫描"
    prompt: |
      内网渗透：
      1. 探测未授权接口
      2. 验证nday漏洞
      3. 收集敏感配置
    tools: ["nuclei", "fscan", "spray"]

  - id: check_cred
    type: validation
    name: "通用凭证检查"
    prompt: |
      分析收集的凭证：
      - 域管理员凭证
      - 通用本地管理员密码
      评估横向移动路径

  - id: priv_escalate
    type: operation
    name: "凭证利用"
    prompt: |
      使用凭证横向移动：
      尝试登录域控/堡垒机/集权设备
    tools: ["rdp", "ssh", "wmi"]

  - id: success
    type: result
    name: "生成渗透测试报告"
    prompt: |
      整理报告：攻击链路图、漏洞详情、修复建议

edges:
  - from: start
    to: subdomain_enum

  - from: subdomain_enum
    to: port_scan
    condition: "成功枚举到存活子域名"

  - from: port_scan
    to: vuln_detect
    condition: "识别到开放服务"

  - from: vuln_detect
    to: check_vuln

  - from: check_vuln
    to: exploit_rce
    condition: "如果发现RCE类型漏洞"

  - from: check_vuln
    to: deep_recon
    condition: "如果未发现可利用漏洞"

  - from: deep_recon
    to: check_vuln
    condition: "深度信息收集后重新评估"

  - from: exploit_rce
    to: deploy_implant

  - from: deploy_implant
    to: check_foothold

  - from: check_foothold
    to: internal_recon
    condition: "如果C2连接稳定"

  - from: check_foothold
    to: try_alternative
    condition: "如果连接失败或被检测"

  - from: check_cred
    to: priv_escalate
    condition: "如果发现域管凭证或通用密码"

  - from: check_cred
    to: exploit_internal
    condition: "如果未发现高价值凭证"

  # ... 其他边定义
```

当Runtime加载YAML时，在内存中**构建有向无环图（DAG）**：节点成为顶点，边成为有向连接。Runtime执行节点时，**将从该节点出发的所有边的condition编译到prompt中**，让AI根据上下文和执行结果判断路径。

#### 2.3.3 Tool：工具生态

Tool系统采用**三层架构**：Builtin Tool（Runtime内置能力）、ENV（隔离执行空间）、Tool SDK（常用函数封装）。分层设计保证核心能力稳定性，支持领域工具灵活扩展，通过环境隔离确保安全性和可控性。

##### 2.3.3.1 Builtin Tool

Builtin Tool是**Runtime内置的基础能力**，直接集成在Runtime中，无需外部依赖。主要包括**APG图操作**和**基础函数**两类。APG图操作提供图查询能力（get_neighbors、find_path、find_alternative_path）和图构建能力（动态添加节点、修改边条件、调整图结构）。攻击路径失败时，Runtime可调用find_alternative_path寻找备选路径，或通过图构建能力动态调整APG。

基础函数类似Claude Code的内置能力，包括上下文查询（get_context、query_history、get_node_output）、文件操作（read/write/edit）、进程管理等。这些基础能力让节点访问全局上下文、操作文件系统、执行基本系统调用，无需依赖外部ENV。

Builtin Tool的设计原则是**最小化但完备**，只包含APG执行和Runtime运行必需的核心能力。

##### 2.3.3.2 ENV：工具执行环境

**Runtime与Tool环境的隔离原则**

Tool系统设计遵循**执行环境隔离**（execution environment isolation）原则：Runtime负责APG图遍历和调度，Tool在隔离的沙箱环境中执行具体操作。这种分离带来多重技术优势。首先是**环境纯净性**（Environment Purity），Runtime的执行状态不受Tool副作用影响，即使工具执行失败或产生意外输出，也不会污染Runtime的内部状态。其次是**故障隔离**（Fault Isolation），工具环境崩溃不会导致Runtime状态丢失，系统可以保持APG执行的连续性。此外，ENV实例可实现**快速恢复**（Rapid Recovery），当工具环境出现问题时可迅速重建或切换到备用实例。最后，这种设计支持**并发能力**（Concurrency），可启动多个ENV实例实现工具调用的并行化，提升整体执行效率。

实现层面，我们采用**容器化方案**：
- Kali Linux作为基础镜像提供标准化的安全工具集
- playwright MCP提供浏览器自动化和Web交互能力
- terminal MCP暴露Shell接口支持命令行工具调用
- python MCP支持动态脚本执行，充分利用LLM在代码生成方面的能力优势。

##### 2.3.3.3 Tool SDK：基于RAG的按需加载

攻击性安全领域存在大量专业工具（sqlmap、nuclei、masscan、metasploit等）。若将每个工具注册为独立的MCP/Tool，会导致严重的**上下文污染**（context pollution）问题：数十个工具的文档和接口定义占用大量上下文窗口，稀释任务相关信息的注意力权重。

Tool SDK采用**基于检索增强生成（Retrieval-Augmented Generation, RAG）的按需加载机制**。首先，我们提供offensive-infra Python包作为统一封装层，将所有工具的调用接口标准化。其次，将工具文档和使用示例进行向量化存储。在执行过程中，Runtime根据节点的tool声明进行动态检索，通过RAG检索相关工具文档片段。最后，仅将当前需要的工具文档及时注入到prompt上下文中。这种按需加载机制确保**上下文利用效率最大化**：在任意时刻，上下文只包含当前节点执行所需的最小工具集，避免不相关工具信息的干扰。

|   |   |   |   |
|---|---|---|---|
|攻击阶段|工具名称|ATT&CK映射|仓库链接|
|**Pre-Exploit**|gogo|T1046|[gogo](https://github.com/chainreactors/gogo)|
||fingers|T1592|[fingers](https://github.com/chainreactors/fingers)|
||spray|T1083|[spray](https://github.com/chainreactors/spray)|
||zombie|T1110|[zombie](https://github.com/chainreactors/zombie)|
||neutron|T1190|[neutron](https://github.com/chainreactors/neutron)|
||Ina|T1594|[Ina](https://github.com/chainreactors/Ina)|
||Ani|T1596|[Ani](https://github.com/chainreactors/Ani)|
||templates|-|[templates](https://github.com/chainreactors/templates)|
|**Bridge**|rem|T1090|[rem-community](https://github.com/chainreactors/rem-community)|
||proxyclient|T1090.001|[proxyclient](https://github.com/chainreactors/proxyclient)|
|**Post-Exploit**|malice-network|T1071  <br>T1573|[malice-network](https://github.com/chainreactors/malice-network)|
||malefic|上百个插件  <br>覆盖各阶段|[malefic](https://github.com/chainreactors/malefic)|
||IoM-gui|-|[IoM-gui](https://github.com/chainreactors/IoM-gui)|
||mals|-|[mals](https://github.com/chainreactors/mals)|

#### 2.3.4 Context：全局上下文管理

**Context的概念**

APG的Context与底层Agent Runtime（如Claude Code）的context管理是两个独立的层次。底层Agent Context管理LLM的对话历史、token窗口、自动压缩等，这是Runtime调用AI模型时的会话上下文，由底层框架控制。APG Context则管理APG执行过程中的所有节点状态、决策路径、关键数据，这是Runtime维护的APG执行上下文，独立于底层AI的会话管理。

两者的关键区别在于生命周期和控制权：底层Agent Context可能在长时间执行中被压缩或遗忘，APG Context必须完整保留整个执行链路的所有信息，不受底层AI会话管理的影响。

**实现方式**

APG Context采用JSONLines格式持久化存储。每个节点执行完成后，Runtime将该节点的完整信息序列化为一行JSON记录，追加写入实例文件。每行JSON包含节点ID、时间戳、输入、输出、执行状态、分支决策、异常信息等完整上下文。文件按执行顺序追加，每次节点执行对应一行，节点间的依赖关系通过节点ID和时间戳建立。这种扁平化的行式存储在需要时可重建为Context Tree，通过分析节点的父子关系和分支选择，构建树形的执行路径视图。

**设计目标**

Context设计支持三个核心能力。Checkpoint机制确保任意节点执行后，完整的执行状态已持久化到文件，系统崩溃或中断不会丢失已执行的节点信息。Resume功能允许通过读取JSONLines文件，Runtime可恢复到最后一个成功节点的状态，继续执行后续节点，无需重新执行整个攻击链。可观测性重放则利用JSONLines文件记录的APG执行完整细节——每个节点的输入输出、AI的决策依据、分支选择原因、异常发生时机，可用于事后分析、调试APG定义、审计攻击过程。

#### 2.3.5 Prompt Compiler: 编译机制

**编译器视角的Prompt生成**

Prompt编译是Runtime的核心职责，负责将APG的静态图定义与动态执行上下文融合，生成可由底层AI模型执行的prompt。该过程在功能上类似于传统编译器的代码生成阶段，但编译目标是**结构化自然语言指令**而非机器码。编译质量直接影响AI执行的准确性和可靠性——模糊的prompt导致不确定性输出，精确的prompt产生符合预期的结果。

**结构化Prompt模板**

Runtime采用XML-like标签作为prompt模板语言，提供结构化组织（通过标签分离不同语义成分）、数据绑定（支持动态数据注入到模板占位符）、呈现分离（内容逻辑与展示格式解耦）等特性。

Runtime将节点定义编译为包含以下组件的结构化prompt：角色定义（Role）设定AI的身份和专业背景，任务描述（Task）明确当前节点的执行目标，上下文数据（Context）注入全局上下文树的相关信息，操作指南（Instructions）提供详细的执行步骤和注意事项，条件约束（Constraints）包含下游路径的分支条件（从边定义编译），输出格式（Output Schema）定义结构化输出的schema约束。

**类型驱动的编译策略**

不同类型的节点采用差异化的编译策略。**意图节点**强调任务理解和初始状态设定，编译时注入用户输入和配置参数。**操作节点**强调执行细节和工具使用，编译时注入few-shot示例和工具文档（通过RAG检索）。**校验节点**强调判断标准和路径选择，编译时注入所有出边条件作为决策选项。**结果节点**强调输出规范和完整性验证，编译时注入结果schema和质量要求。

以我们的企业红队渗透测试APG中的**凭证利用（priv_escalate）****节点为例，展示从****APG DSL + 全局上下文 → 可执行prompt**的完整编译过程。

**输入1：APG DSL中的节点定义**

```
- id: priv_escalate
  type: operation
  name: "凭证利用"
  prompt: |
    使用获取的通用凭证进行横向移动：
    1. 尝试登录域控制器
    2. 尝试登录堡垒机/跳板机
    3. 尝试登录其他集权设备（监控平台、安全设备）
    记录每次尝试的结果和获得的权限级别。
  tools: ["rdp", "ssh", "wmi", "psexec"]
  output_schema:
    type: "object"
    properties:
      accessed_systems: "array"
      privilege_level: "string"
      next_action: "string"
```

**输入2：当前全局上下文**（Runtime从全局上下文树中提取相关信息）

从内网扫描阶段收集的关键信息：

- **通用凭证**：`administrator / P@ssw0rd123`（从内网未授权Redis获取）
- **内网拓扑**：

- 域控：`10.10.1.10` (dc01.corp.local)
- 堡垒机：`10.10.1.20` (bastion.corp.local)
- 监控平台：`10.10.1.30` (monitor.corp.local)

- **当前立足点**：Web服务器 `10.10.2.50`，普通用户权限
- **可用的下游路径**：

- `check_privilege` - 验证是否成功控制集权设备
- `exploit_internal` - 如果凭证无效，继续利用其他漏洞

**输出：编译后的完整prompt**（结构化XML格式，发送给通用Agent Runtime执行）

```
<prompt>
  <role>
    你是一名资深红队专家，正在执行企业网络渗透测试的内网横向移动阶段。
    你已经建立了初始立足点，并获取了可能的通用凭证，现在需要尝试访问集权设备。
  </role>
  <task>
    你处于凭证利用（priv_escalate）节点。前序步骤已完成内网扫描并获取通用凭证，
    现在需要使用这些凭证尝试登录关键设备，验证凭证有效性并评估权限级别。
  </task>
  <context>
    ## 当前立足点
    - 主机：10.10.2.50 (web-server-01)
    - 权限：普通用户 (www-data)
    - C2连接：稳定

    ## 获取的凭证
    - 用户名：administrator
    - 密码：P@ssw0rd123
    - 来源：内网未授权Redis (10.10.2.100)
    - 备注：疑似域管理员或本地管理员通用密码

    ## 识别的集权设备
    1. 域控制器
       - IP: 10.10.1.10
       - 主机名: dc01.corp.local
       - 开放端口: 88(Kerberos), 389(LDAP), 445(SMB), 3389(RDP)

    2. 堡垒机
       - IP: 10.10.1.20
       - 主机名: bastion.corp.local
       - 开放端口: 22(SSH), 3389(RDP)

    3. 监控平台
       - IP: 10.10.1.30
       - 主机名: monitor.corp.local
       - 开放端口: 443(HTTPS), 22(SSH)

    ## 执行历史
    - [subdomain_enum] 发现15个子域名
    - [port_scan] 识别23个存活主机
    - [vuln_detect] 发现Weblogic RCE (CVE-2023-21839)
    - [deploy_implant] 成功部署malefic implant
    - [internal_scan] 发现Redis未授权访问，获取凭证
  </context>
  <instructions>
    使用获取的凭证 (administrator / P@ssw0rd123) 进行横向移动：

    1. 优先级排序
       - 首先尝试域控（价值最高）
       - 其次堡垒机（横向跳板）
       - 最后监控平台（可能有敏感日志）

    2. 登录方式选择
       - 域控：尝试 WMI (wmi) → RDP (rdp) → PSExec (psexec)
       - 堡垒机：尝试 SSH (ssh) → RDP (rdp)
       - 监控平台：尝试 SSH (ssh)

    3. 权限验证
       - 验证是否为域管理员权限（whoami /groups）
       - 检查本地管理员权限（net localgroup administrators）
       - 测试敏感操作权限（如：dump SAM、访问LSASS）

    4. 痕迹控制
       - 避免触发告警（不要大量失败尝试）
       - 记录成功的登录方式供后续使用
       - 如果被阻断，立即停止并记录
  </instructions>
  <tools>
    可用工具（通过malefic C2调用）：
    - rdp: 远程桌面登录
    - ssh: SSH登录
    - wmi: WMI远程命令执行
    - psexec: PSExec服务创建

    使用示例：
    wmi -target 10.10.1.10 -u administrator -p 'P@ssw0rd123' -c 'whoami'
  </tools>
  <branches>
    基于登录结果，选择下游路径：

    - 如果成功登录域控或堡垒机，获得高权限
      → 选择 check_privilege (验证集权设备权限)

    - 如果凭证无效或被阻断
      → 选择 exploit_internal (继续利用其他内网漏洞)

    - 如果部分成功（仅登录监控平台等低价值目标）
      → 继续当前节点，尝试其他设备
  </branches>
  <output-format>
    返回JSON格式：
    {
      "accessed_systems": [
        {
          "target": "10.10.1.10 (dc01.corp.local)",
          "method": "wmi",
          "success": true,
          "privilege": "Domain Admin",
          "notes": "成功执行whoami，确认域管理员权限"
        }
      ],
      "privilege_level": "domain_admin|local_admin|user|failed",
      "next_action": "check_privilege|exploit_internal|continue",
      "reasoning": "详细说明尝试过程和决策依据"
    }
  </output-format>
</prompt>
```

这个编译过程展示了Runtime如何将**节点的简洁定义**和**丰富的全局上下文**融合为完整的AI执行指令。不是盲目尝试所有凭证，而是基于内网拓扑、设备价值、权限级别进行**优先级排序**和**策略选择**。Runtime进行**编译时优化**（合并重复信息、调整结构权重）和**动态优化**（根据执行历史调整提示强度），将APG的图结构逻辑自然嵌入到通用Agent可理解的prompt中。

#### 2.3.6 Guardrail：安全边界控制

Guardrail是Runtime的安全边界控制机制，防止AI执行破坏性或越权操作。

**风险分级**

工具调用按风险分为三级。安全操作包括信息收集（端口扫描、域名枚举）和只读操作（查看文件、网络探测），可直接执行。危险操作包括主动漏洞利用（exploit执行、SQL注入）、凭证攻击（密码爆破）、C2部署，需要人工审核。破坏性操作包括删除文件、修改配置、重启服务，强制阻断并审核。

**拦截机制**

Guardrail在工具调用前拦截：

1. 检查工具类型和参数（如检测`rm -rf`、`DROP TABLE`等危险模式）
2. 验证目标是否在授权范围（IP白名单、域名范围）
3. 危险操作触发人工审核，展示操作详情和影响评估
4. 审核通过则执行，拒绝则作为Error处理，触发降级或路径搜索

**授权模式**

Guardrail支持两种授权模式。交互模式要求危险操作实时确认，适用于未知环境的首次测试。预授权模式允许预定义授权规则（如"允许对10.10.0.0/16的端口扫描"），匹配规则的操作自动通过，其他仍需审核。Guardrail被拒绝的操作作为Error处理，可触发工具降级或提升为Raise进行路径搜索。

### 2.4 语义程序

通过前述章节对APG核心组件和Runtime执行机制的系统性阐述，我们可以对APG的本质做出形式化定义：**APG是一种面向AI执行的领域特定程序（Domain-Specific Program for AI Execution）**，它将专家的决策知识编码为可计算的图结构，通过Runtime解释执行。

**程序性特征**

APG满足程序的基本定义：

1. **确定性语法**：YAML DSL定义了无歧义的图结构语法
2. **执行语义**：Runtime提供明确的图遍历和prompt编译语义
3. **输入输出接口**：意图节点定义输入，结果节点定义输出
4. **控制流结构**：支持顺序、分支、循环（通过回边）等控制流模式

**与传统程序的本质差异**

|   |   |   |
|---|---|---|
|维度|传统程序|APG|
|**执行基底**|CPU指令集|大语言模型|
|**编译目标**|机器码|结构化自然语言prompt|
|**控制流语义**|确定性跳转（布尔谓词）|概率性转移（自然语言条件）|
|**价值来源**|算法效率|专家经验编码完备性|

**知识的可执行化与可传承性**

一个经过多场景验证的APG（如企业红队渗透测试）类似于软件工程中经过充分测试的开源库——它封装了最佳实践，可直接复用，并能随领域知识演进而更新。

## 3. 总结与展望

### 3.1 研究贡献

本文提出Agent Pattern Graph（APG）作为AI时代攻击模式的结构化中间表示，验证了核心假设：专家的安全测试决策逻辑可以被形式化表达，并由AI系统直接解释执行。

研究的核心贡献体现在三个层面。在理论层面，我们提出了APG形式化框架，定义了节点、边、SubGraph、异常等核心概念，建立了混合语义的执行模型（结构化控制流+自然语言决策），为AI驱动的安全测试提供了理论基础。在系统层面，我们设计并实现了Runtime执行引擎，包括图遍历机制、prompt编译器、全局上下文管理、工具调度系统等核心组件，证明了该架构的工程可行性。在实践层面，我们提供了完整的工程实现路径，包括YAML DSL语法、结构化prompt模板、基于RAG的工具加载机制等，为后续研究和应用提供了可复现的技术方案。

APG系统采用分层架构，包含两个核心组件。APG（Attack Pattern Graph）定义攻击模式的What和When——通过图结构表达专家的决策模式，节点描述具体行动，边描述决策条件。Runtime实现攻击模式的How——作为APG与AI能力间的桥梁，通过prompt编译、上下文管理、工具调度实现图的动态执行。

### 3.2 研究局限与未来工作

本研究存在三个主要局限。首先是实证验证不足，目前缺乏大规模实证研究验证APG在真实攻击场景中的有效性和可靠性。虽然我们提出了完整的理论框架和技术方案，但需要更多实际案例和对比实验来量化评估APG相对于传统方法的优势。其次是形式化程度有限，APG的执行语义尚未完全形式化，特别是混合语义（自然语言+程序化验证）的理论基础需进一步研究。边条件的自然语言表达虽然提供了灵活性，但其语义解释依赖于底层AI模型，缺乏严格的形式化语义模型。最后是工程成熟度问题，Runtime仍处于原型阶段，性能优化、错误处理、可观测性等工程问题有待系统性解决。例如，大规模图的遍历效率、长时间执行的上下文管理开销、异常处理的完备性等都需要进一步优化和验证。

未来工作可从三个方向展开。在执行优化方面，可引入JIT编译技术将高频执行路径固化为优化链路，减少运行时开销；开发并行调度机制支持DAG中独立节点的并行执行，提升整体效率；研究自适应上下文管理策略，基于节点执行历史动态调整上下文保留策略。在智能化增强方面，可通过机器学习识别常见的路径穷尽模式，实现异常模式学习和自动恢复；探索从自然语言描述或攻击日志自动构建APG的方法，降低专家知识编码成本；开发APG执行质量的量化指标和自动化评估工具，支持APG的持续优化。在生态系统构建方面，需要建立APG Marketplace作为专家经验的共享平台，支持APG的发布、版本管理、质量评级；丰富Tool SDK覆盖更多攻击阶段和技术栈，构建完整的攻击工具生态；推动APG DSL和Runtime接口的标准化，促进生态互操作性和社区协作。

### 3.3 结论

APG与Runtime构成了AI驱动安全测试的实验性框架，初步验证了一个核心理念：专家决策逻辑的结构化表达是可行的，AI对这种表达的理解和执行是有效的。

APG代表了AI驱动安全测试的一个研究方向：从编写精确的攻击脚本转向描述专家的决策模式和执行约束。这个领域的探索刚刚开始，需要更多研究者和实践者的参与，共同推进方法论和工程实践的成熟。