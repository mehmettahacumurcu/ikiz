# ikiz

[**Türkçe**](README.md) · **English**

Ikiz lets you monitor and manage two or more Windows PCs on a local network from one web dashboard. Each PC runs an agent on port 7777. Open the dashboard at `http://localhost:7777` on a PC running the agent, or at `http://<ip>:7777` from another device on the LAN.

| Feature | What you can do |
| --- | --- |
| Overview | Monitor CPU, RAM, GPU utilization, VRAM, temperature, power, storage, network, and the busiest processes. |
| Claude Code | View live and recent sessions, their status, working directory, latest response, and Claude links. |
| Files | Browse two PCs side by side, upload files by drag and drop, and transfer files between PCs. |
| Terminal | Run PowerShell commands on a selected PC. |
| Keyboard and mouse | Check, start, or stop Deskflow. |
| Audio | Play audio from one PC through another using WASAPI loopback. |
| Local LLMs | Install llama.cpp, share a GPU through `rpc-server`, and split model inference across GPUs with `llama-server`. |
| Notifications | Get alerts when a Claude task completes, a GPU heats up, a disk fills, or a PC disconnects. |

## MCP for Claude Code

Each agent serves MCP at `/mcp`. The setup script registers each PC's server (such as `ikiz-pc1` and `ikiz-pc2`) in Claude Code at user scope. Available tools:

`run_command`, `pc_status`, `read_file`, `write_file`, `list_dir`, `send_file`, `transfer_status`, `claude_sessions`, `notify`

## Setup

Clone the repository on each PC and run these commands on the first PC:

```powershell
git clone https://github.com/mehmettahacumurcu/ikiz.git D:\dev\ikiz
cd D:\dev\ikiz
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC2
```

On the other PC, open its local clone and use the first PC's IP address and the token shown on its dashboard's setup page:

```powershell
powershell -ExecutionPolicy Bypass -File .\kur.ps1 -Ad PC1 -Token <token> -Esler "PC2=http://<ip>:7777"
```

Agents that share a token discover each other via UDP broadcasts on port 7779, even when DHCP changes their addresses. Run the setup script in an elevated PowerShell window to install the firewall rule.

## Security

The token grants command execution and file access on agents that share it. Keep the token in the local `config.json` file. Agent HTTP traffic is unencrypted on the LAN. Use Ikiz on a trusted local network and keep port 7777 off the public internet. To restrict access to the current PC, start the agent with `IKIZ_HOST=127.0.0.1`.
