"""
Logical Prompting Engine for BRIXBY (inspired by GitHub gh-aw agentic workflows)

Transforms user requests into structured, actionable tasks using
multi-step logical reasoning (Chain of Thought).

From: github.com/github/gh-aw - Agentic Workflows
     github.com/whxue02/axxess2026 - Emergency fall detection
"""

import json
import re
from typing import Dict, List, Optional, Tuple


class LogicalPromptEngine:
    """
    Uses logical prompting (CoT - Chain of Thought) to:
    1. Break down complex requests into subtasks
    2. Generate structured task descriptions
    3. Handle emergency commands with priority routing
    4. Create agentic workflows from natural language
    """
    
    # Emergency keywords that trigger immediate response
    EMERGENCY_KEYWORDS = {
        "fall", "help", "emergency", "sos", "mayday",
        "hurt", "pain", "chest", "breathe", "faint",
        "crashed", "accident", "bleeding", "unconscious"
    }
    
    # Task complexity indicators
    COMPLEXITY_MARKERS = {
        "high": ["build", "create", "design", "implement", "develop"],
        "medium": ["add", "update", "modify", "change", "fix"],
        "low": ["check", "show", "list", "get", "view"]
    }
    
    def __init__(self, ollama_client=None):
        self.ollama = ollama_client
        
    async def analyze_request(self, user_input: str, context: Dict = None) -> Dict:
        """
        Logical analysis of user request using Chain of Thought.
        
        Returns:
        {
            "is_emergency": bool,
            "priority": "high|medium|low",
            "intent": str,
            "subtasks": [{"task": str, "type": str, "deps": []}],
            "required_tools": [str],
            "estimated_complexity": "high|medium|low",
            "reasoning": str  # CoT explanation
        }
        """
        prompt = self._build_analysis_prompt(user_input, context)
        
        if self.ollama:
            try:
                raw = await self.ollama.generate(prompt)
                return self._parse_analysis(raw, user_input)
            except Exception as e:
                print(f"Logical analysis error: {e}")
        
        # Fallback: simple keyword analysis
        return self._simple_analysis(user_input)
    
    def _build_analysis_prompt(self, user_input: str, context: Dict = None) -> str:
        """Build Chain of Thought prompt for logical reasoning."""
        return f"""You are BRIXBY's Logical Prompt Engine. Analyze the user's request using step-by-step reasoning.

User Request: "{user_input}"

Context: {json.dumps(context or {}, indent=2)}

Think through this step-by-step:

Step 1: Is this an EMERGENCY?
- Check for keywords: {', '.join(self.EMERGENCY_KEYWORDS)}
- If emergency: priority = HIGH, skip to Step 5

Step 2: What is the user's INTENT?
- Information request? (who, what, where, when)
- Action request? (turn on, block, scan, etc.)
- Configuration request? (set, update, configure)

Step 3: What are the SUBTASKS needed?
- Break complex requests into 3-5 actionable steps
- Each subtask should be specific and achievable
- Note dependencies between tasks

Step 4: What TOOLS are needed?
- Network tools: scan, block, allow
- AI tools: chat, analyze, decide
- Home Assistant: light, switch, climate, etc.
- External: Telegram, camera, etc.

Step 5: What is the COMPLEXITY?
- Low: Simple query or single action
- Medium: Multiple steps, some configuration
- High: Complex workflow, multiple systems

Step 6: Generate structured output.

You MUST respond with ONLY valid JSON (no markdown, no ```json):
{{
  "is_emergency": true/false,
  "priority": "high/medium/low",
  "intent": "brief description",
  "reasoning": "your step-by-step analysis",
  "subtasks": [
    {{"task": "specific action", "type": "scan|block|query|config|action", "deps": []}}
  ],
  "required_tools": ["tool1", "tool2"],
  "estimated_complexity": "high/medium/low"
}}
"""
    
    def _parse_analysis(self, raw: str, original: str) -> Dict:
        """Parse LLM response into structured analysis."""
        try:
            # Clean response
            clean = raw.strip().removeprefix("```json").removeprefix("```").removesuffix("```").strip()
            result = json.loads(clean)
            
            # Validate required fields
            required = ["is_emergency", "priority", "intent", "subtasks"]
            if all(k in result for k in required):
                return result
        except Exception:
            pass
        
        return self._simple_analysis(original)
    
    def _simple_analysis(self, user_input: str) -> Dict:
        """Fallback simple keyword-based analysis."""
        lower = user_input.lower()
        
        # Check for emergency
        is_emergency = any(kw in lower for kw in self.EMERGENCY_KEYWORDS)
        
        # Determine priority
        if is_emergency:
            priority = "high"
        elif any(k in lower for k in ["urgent", "asap", "immediately"]):
            priority = "high"
        elif any(k in lower for k in ["when you can", "later", "eventually"]):
            priority = "low"
        else:
            priority = "medium"
        
        # Extract intent
        if "scan" in lower or "who is" in lower:
            intent = "network_scan"
            subtasks = [{"task": "Scan network for devices", "type": "scan", "deps": []}]
            tools = ["network.scan"]
        elif "block" in lower:
            intent = "block_device"
            subtasks = [{"task": "Block specified device", "type": "block", "deps": []}]
            tools = ["network.block"]
        elif "turn on" in lower or "turn off" in lower:
            intent = "ha_control"
            subtasks = [{"task": "Control Home Assistant device", "type": "action", "deps": []}]
            tools = ["ha.control"]
        elif is_emergency:
            intent = "emergency_response"
            subtasks = [
                {"task": "Detect emergency type", "type": "query", "deps": []},
                {"task": "Notify emergency contacts", "type": "action", "deps": ["Detect emergency type"]},
                {"task": "Provide assistance instructions", "type": "action", "deps": ["Detect emergency type"]}
            ]
            tools = ["telegram.send", "guardian.sos"]
        else:
            intent = "general_query"
            subtasks = [{"task": "Process with AI chat", "type": "query", "deps": []}]
            tools = ["ollama.chat"]
        
        return {
            "is_emergency": is_emergency,
            "priority": priority,
            "intent": intent,
            "reasoning": f"Simple keyword analysis of: {user_input}",
            "subtasks": subtasks,
            "required_tools": tools,
            "estimated_complexity": "low" if not is_emergency else "high"
        }
    
    async def generate_task_description(self, analysis: Dict) -> str:
        """
        Generate a well-structured task description for GitHub Copilot or
        internal task system (from gh-aw agentic workflows).
        """
        if not self.ollama:
            return self._simple_task_description(analysis)
        
        prompt = f"""Based on this analysis, write a clear, actionable task description.

Analysis: {json.dumps(analysis, indent=2)}

The task description should:
1. Use imperative language ("Implement X", "Add Y", "Update Z")
2. Provide clear context and acceptance criteria
3. Be specific about expected outcomes
4. Note dependencies between subtasks
5. Include technical details where relevant

Format as markdown with clear sections:
## Task: [Title]
### Context
[Why this task matters]

### Subtasks
1. [Specific action with expected outcome]
2. [Another action...]

### Acceptance Criteria
- [ ] Criterion 1
- [ ] Criterion 2

### Technical Notes
[Any relevant technical details]
"""
        
        try:
            return await self.ollama.generate(prompt)
        except Exception as e:
            print(f"Task generation error: {e}")
            return self._simple_task_description(analysis)
    
    def _simple_task_description(self, analysis: Dict) -> str:
        """Generate simple task description without LLM."""
        intent = analysis.get("intent", "unknown")
        subtasks = analysis.get("subtasks", [])
        
        desc = f"## Task: {intent.replace('_', ' ').title()}\n\n"
        desc += f"### Context\nPriority: {analysis.get('priority', 'medium')}\n"
        desc += f"Emergency: {analysis.get('is_emergency', False)}\n\n"
        
        desc += "### Subtasks\n"
        for i, task in enumerate(subtasks, 1):
            desc += f"{i}. {task.get('task', 'Unknown task')}\n"
        
        desc += "\n### Required Tools\n"
        for tool in analysis.get("required_tools", []):
            desc += f"- {tool}\n"
        
        return desc
    
    async def handle_emergency_command(self, user_input: str, member_name: str = None) -> Dict:
        """
        Handle emergency commands with immediate priority.
        From: github.com/whxue02/axxess2026 - Fall detection system
        """
        analysis = await self.analyze_request(user_input)
        
        if not analysis.get("is_emergency"):
            return {"handled": False}
        
        # Immediate actions for emergencies
        result = {
            "handled": True,
            "type": "emergency",
            "member": member_name,
            "analysis": analysis,
            "actions_taken": []
        }
        
        # 1. Send immediate SOS via Telegram
        try:
            from core.telegram import send_telegram_message
            msg = f"🚨 <b>EMERGENCY ALERT</b>\n"
            if member_name:
                msg += f"Family member: {member_name}\n"
            msg += f"Command: {user_input}\n"
            msg += f"Time: {__import__('time').strftime('%H:%M:%S')}"
            
            await send_telegram_message(msg)
            result["actions_taken"].append("telegram_sos_sent")
        except Exception as e:
            print(f"Emergency Telegram error: {e}")
        
        # 2. Trigger guardian SOS
        try:
            from core.guardian import handle_sos
            import asyncio
            from services.ha import _sync_loop
            
            if _sync_loop and not _sync_loop.is_closed():
                asyncio.run_coroutine_threadsafe(
                    handle_sos(member_name, location_hint="via voice command"),
                    _sync_loop
                )
                result["actions_taken"].append("guardian_sos_triggered")
        except Exception as e:
            print(f"Guardian SOS error: {e}")
        
        # 3. If fall detected, trigger camera snapshot
        if "fall" in user_input.lower():
            try:
                from services.camera_monitor import get_monitor
                monitor = get_monitor()
                status = monitor.get_status()
                if status.get("running"):
                    result["actions_taken"].append("camera_monitoring_active")
                    result["camera_status"] = status
            except Exception as e:
                print(f"Camera check error: {e}")
        
        return result


# Global instance
_engine: Optional[LogicalPromptEngine] = None


def get_engine() -> LogicalPromptEngine:
    """Get or create the global engine instance."""
    global _engine
    if _engine is None:
        try:
            from core.ollama import get_ollama
            ollama = get_ollama()
            _engine = LogicalPromptEngine(ollama)
        except Exception as e:
            print(f"Logical engine init error: {e}")
            _engine = LogicalPromptEngine()
    return _engine


async def process_with_logical_prompting(user_input: str, context: Dict = None) -> Dict:
    """
    Main entry point for logical prompting system.
    Use this in orchestrator.py for enhanced request processing.
    """
    engine = get_engine()
    analysis = await engine.analyze_request(user_input, context)
    
    # Generate task description if needed
    if analysis.get("estimated_complexity") in ("medium", "high"):
        task_desc = await engine.generate_task_description(analysis)
        analysis["task_description"] = task_desc
    
    # Handle emergency if detected
    if analysis.get("is_emergency"):
        emergency_result = await engine.handle_emergency_command(
            user_input,
            context.get("member_name") if context else None
        )
        analysis["emergency_handling"] = emergency_result
    
    return analysis
