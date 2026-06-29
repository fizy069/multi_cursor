# Shared Workspace – Live Cursor Tracking Backend

## Objective

Develop a backend for a shared workspace application where multiple users can see each other's cursor movements in real-time. The primary focus is on tracking and broadcasting cursor positions without the functionality of text editing.

## Background

Live cursor tracking is essential in collaborative environments like design tools and shared whiteboards, where seeing participant activity can enhance teamwork and spatial awareness. This feature is crucial for applications where real-time interaction and awareness of other users' focus and actions are beneficial.

## Problem Statement

The goal of this assignment is to create a backend that supports the tracking and live broadcast of cursor positions in a shared digital workspace. Each participant's cursor will be represented on all other participants' screens, updated in real-time as they move across the workspace. This system should ensure smooth and efficient communication of cursor data among multiple clients connected to a session.

## Key Features to Implement

1. **Real-time Cursor Tracking:**
   - Efficiently capture and broadcast the x and y coordinates of each user's cursor within the shared workspace.
   - Ensure cursor data includes user identification (e.g., unique color or label).
2. **Session Management:**
   - Manage user sessions to handle connections, disconnections, and reconnections.
   - Track active users and their corresponding cursor states.
3. **WebSocket Communication:**
   - Implement WebSocket for continuous two-way communication between clients and the server.
   - Ensure that cursor position updates are transmitted with minimal latency.
4. **Multi-Server Setup:**
   - Assume that this server will be deployed in a real world environment where there will be multiple replicas of the same. Servers can be killed, restarted or upgraded at arbitrary times and document the infrastructure and/or client requirements for handling the same.

## Requirements

1. **Technology Stack:**
   - Backend: Choose between Node.js with Express, Python with Flask, or another suitable framework capable of handling WebSockets.
   - Real-time Communication: WebSocket technology (e.g., Socket.IO for Node.js or Flask-SocketIO for Python).
2. **Functional Requirements:**
   - The system should support real-time tracking and broadcasting of cursor positions for at least 100 concurrent users.
   - Cursors must be updated on all client screens with minimal delay to ensure real-time interaction.
3. **Non-functional Requirements:**
   - Scalability: The system should be scalable to accommodate more users via horizontal scaling.
   - Performance: Cursor broadcast and updates must be efficient and handle high-frequency movements smoothly.

## Expected Deliverables

1. **Source Code:**
   - Complete backend source code along with a basic client for demonstrating functionality.
2. **Documentation:**
   - Detailed setup instructions, including environment setup and server deployment.
   - Documentation on how to deploy the backend in case of multiple load-balanced servers.
3. **Testing:**
   - Provide test cases or web-client to simulate multiple users connecting and moving cursors around the shared workspace.

## Evaluation Criteria

- **Functionality:** The system accurately tracks and broadcasts cursor positions in real-time.
- **Performance:** The backend handles the specified number of users and cursor update frequency without noticeable lag.
- **Code Quality:** Code should be organised and adhere to best practices.
- **Documentation:** Documentation should be clear, thorough, and enable easy setup and testing.
