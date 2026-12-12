# AI_LOG.md

**AI tool:** Claude (Claude app with coding and file tools)  
**Usage:** One AI assistant, one continuous chat for the project.  
**Conversation history:** Available for review.

## Five Most Useful Prompts

### 1. Understanding the Project before implementation

**Prompt:**

first read this assignment properly and explain what exactly we need to build. i want to understand all 3 tasks, their requirements and how they connect before we start coding

**Result:** Claude read through the assignment and described the Knowledge Brain, Inbox Agent and Meeting-to-Scope, along with their functionality and dependencies.

**Importance of the result:** It helped me understand the full system architecture prior to the implementation to avoid building three independent apps.

### 2. Structured prompts & Outputs design

**Prompt:**

our ai responses should not be just a random text. can we develop proper prompt structure for each agent with json output schemas, so that the following agent can use the output without problems? also handle invalid outputs somehow

**Result:** Claude designed reusable prompt templates with well-defined inputs, structured json outputs and requirements for output validation in the agent workflow.

**Importance of the result:** Structured outputs facilitate agent communication and minimize errors caused by unstructured LLM outputs.

### 3. Implementing prompt versioning

**Prompt:**

i want to improve the prompts later without breaking the existing working version. can we maintain prompt versions and compare old and new prompts before replacing anything?

**Outcome:** Claude assisted in setting up a prompt version management approach that allows comparing different versions of prompts and keeping previous versions.

**Why it matters:** It allows prompt improvement tracking and rolling back changes, rather than overwriting working prompts.

### 4. Improving the system based on human feedback

**Prompt:**

when a human edits the ai email reply or corrects an agent output, how can we use that feedback to improve the next response? dont directly change the production prompt without checking it

**Outcome:** Claude helped to create a feedback workflow that captures human corrections, finds recurring problems and creates prompt changes proposals for evaluation.

**Why it matters:** It takes care of the self-improvement requirement. The system should learn from human corrections, but not introduce untested changes into production.

### 5. Evaluating whether the prompts really work

**Prompt:**

what if we have improved a prompt, how do we prove that it really works better? compare both prompts using the same test cases and measure accuracy, json validity, latency and costs. if the new one doesn’t perform better, we should be able to rollback

**Outcome:** Claude helped define an approach to evaluate the prompt performance by using the same test cases and comparing versions.

**Why it matters:** It means that we base our prompt improvements on objective criteria, not subjective opinions. Having the previous version also allows us to rollback.

## Rejected One AI Answer

**Context:** Selection of NVIDIA model for Task 3.

**Prompt:**

which nvdia model??

**AI's suggestion:**

Claude suggested mistralai/mistral-large-4-1t-a52b as the first choice, thinking that it will output the response as structured JSON without consuming hidden reasoning tokens.

**Reasoning:**

The discovery was made that the model was about to be deprecated. At the time of evaluating Task 3, the first attempt to use the API failed because of the time-out at 90 seconds per API call. Despite increasing the time out, the output still failed to return the response as valid JSON.

**Decision:**

The discontinuation of the model took place, while using two Gemini models for comparison in evaluation.

**Evidence:**

See EVAL_LOG.md and EVALS.md for evidence regarding the failed experiment and its implications.

**Lesson learned:**

It is not always a safe practice to make engineering decisions based on AI suggestions.

## Reflection

Claude was helpful during the whole process, however, developing an AI system is not only about prompt generating the output.