@echo off
REM Launches aider pointed at Cloudflare Workers AI's OpenAI-compatible endpoint.
REM Requires CF_ACCOUNT_ID and CF_API_TOKEN to already be set as permanent user
REM env vars (setx CF_ACCOUNT_ID "..." / setx CF_API_TOKEN "..." once, then
REM restart your terminal).
REM Usage: aidercf.bat [model-id] [-- aider args...]
REM   model-id defaults to @cf/meta/llama-3.3-70b-instruct-fp8-fast.
REM   Run this from inside the project folder you want aider to edit.

setlocal

if "%CF_ACCOUNT_ID%"=="" (
    echo CF_ACCOUNT_ID is not set. Set it once with:
    echo   setx CF_ACCOUNT_ID "your-cloudflare-account-id"
    echo then restart your terminal.
    exit /b 1
)
if "%CF_API_TOKEN%"=="" (
    echo CF_API_TOKEN is not set. Set it once with:
    echo   setx CF_API_TOKEN "your-cloudflare-api-token"
    echo then restart your terminal.
    exit /b 1
)

set OPENAI_API_BASE=https://api.cloudflare.com/client/v4/accounts/%CF_ACCOUNT_ID%/ai/v1
set OPENAI_API_KEY=%CF_API_TOKEN%

set MODEL=%~1
if "%MODEL%"=="" (
    set MODEL=@cf/meta/llama-3.3-70b-instruct-fp8-fast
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
aider --model openai/%MODEL% --edit-format diff --map-tokens 0 --no-check-model-accepts-settings %ARGS%
