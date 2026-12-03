@echo off
REM Launches aider pointed at a local LM Studio server.
REM Usage: aider-lmstudio.bat [model-id] [-- aider args...]
REM   model-id defaults to codellama-13b-instruct (must be loaded in LM Studio).
REM   Run this from inside the project folder you want aider to edit.

setlocal
set OPENAI_API_BASE=http://localhost:1234/v1
set OPENAI_API_KEY=lm-studio

set MODEL=%~1
if "%MODEL%"=="" (
    set MODEL=codellama-13b-instruct
) else (
    shift
)

set ARGS=
:collect
if "%~1"=="" goto :run
set ARGS=%ARGS% %1
shift
goto :collect

:run
aider --model openai/%MODEL% --edit-format diff --map-tokens 0 --reasoning-effort none --no-check-model-accepts-settings %ARGS%
