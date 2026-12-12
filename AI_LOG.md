# AI_LOG.md

**AI tool:** Claude (Claude app with coding and file tools)  
**Usage:** One AI assistant, one continuous chat for the entire project.  
**Conversation history:** Available for review. Prompts are copied from the actual conversation.

## Five Most Useful Prompts

### 1. Understanding the project

**Prompt:**

> first read this assignment properly and explain what exactly we need to build. i want to understand all 3 tasks and how they are connected before starting

**Outcome:** Claude explained the three components: Knowledge Brain, Inbox Agent and Meeting-to-Scope. It clarified their responsibilities, technologies and how they communicate through the Knowledge Brain API.

**Why it mattered:** It helped me understand the complete business problem instead of immediately jumping into coding.

### 2. Planning the implementation

**Prompt:**

> how should we start this project? give me the proper folder structure and tell me what to implement first. dont skip any important requirement

**Outcome:** Claude helped organize the project into separate tasks, establish the development structure and plan the implementation sequence.

**Why it mattered:** It gave me a clear starting point and helped avoid building disconnected features.

### 3. Handling model quota limitations

**Prompt:**

> can we use another gemini model

**Outcome:** Claude provided a PowerShell script to identify available models without exposing my API key and helped configure an alternative model.

**Why it mattered:** Quota errors were interrupting my evaluation runs. This helped me continue testing different model configurations.

### 4. Exploring another AI provider

**Prompt:**

> can i use nvdia api keys?

**Outcome:** Claude investigated NVIDIA API access, provided model discovery scripts and added an NVIDIA provider option to the model routers.

**Why it mattered:** It allowed me to experiment with another provider and evaluate its practical reliability. The failed experiment was retained in the evaluation records.

### 5. Final project verification

**Prompt:**

> i want to know is the project done and completed??

**Outcome:** Claude reviewed the implementation and identified outstanding work, including Claude model measurements, documentation, demo video and Git commits.

**Why it mattered:** It helped me identify incomplete deliverables and prioritize the final submission work.

## One AI Answer I Rejected

**Context:** NVIDIA model selection for Task 3.

**Prompt:**

> which nvdia model??

**AI's recommendation:**

Claude recommended `mistralai/mistral-large-4-1t-a52b` as the first choice, expecting it to return structured JSON without spending hidden reasoning tokens.

**Why I rejected it:**

I discovered that the model was approaching deprecation. During Task 3 testing, the first attempt timed out after 90 seconds per call. After increasing the timeout, the model still returned responses without valid JSON, causing the first meeting-processing workflow to fail.

The recommendation was unsuitable for my actual requirements.

**My decision:**

I discontinued that model and used two Gemini models for the evaluation comparison.

**Evidence:**

The failed experiment and its consequences are documented in `EVAL_LOG.md` and `EVALS.md`.

**What I learned:**

An AI model recommendation should not be accepted based only on expected capabilities. Model availability, structured-output reliability, latency and actual evaluation results matter more than theoretical recommendations.

---

**Reflection:** Claude helped me throughout the development process, from understanding the assignment to implementation and debugging. However, I learned that AI-generated suggestions are not always correct. Testing, evaluating and making the final engineering decisions remained my responsibility.