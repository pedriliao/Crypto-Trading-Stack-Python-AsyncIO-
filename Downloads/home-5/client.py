import sys
import socket
import game
now_status = "NOT_IN_ROOM"
player_name = ""


def client_start(server_address, port):
    try:
        socket_client = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        socket_client.connect((server_address,port))
        print(f"localhost: {server_address}, port: {port}")
    except socket.error:
        print(f"Error: cannot connect to server at {server_address} and {port}")
        sys.exit(1)
    return socket_client


def send_receiver(socket_client):
    try:
        while True:
            message = input("Enter message to server (or type 'quit' to exit): ")
            if message == 'quit':
                break
            socket_client.send(message.encode('utf-8'))
            response = socket_client.recv(8192).decode('utf-8')
            if response == "BADAUTH":
                print("Error: You must be logged in to perform this action", file=sys.stderr)
            print(f"there is response: {response}")
    finally:
        socket_client.close()


def login(socket_client):
    global player_name
    username = input("Enter username:")
    password = input("Enter password:")
    message = f"LOGIN:{username}:{password}"
    socket_client.send(message.encode('utf-8'))
    response = socket_client.recv(8192).decode('utf-8')
    if response == "LOGIN:ACKSTATUS:0":
        print(f"Welcome {username}")
        player_name = username
    elif response == "LOGIN:ACKSTATUS:1":
        print(f"User {username} not found", file=sys.stderr)
    elif response == "LOGIN:ACKSTATUS:2":
        print(f"Wrong password for user {username}", file=sys.stderr)
    elif response == "LOGIN:ACKSTATUS:3":
        pass


def register(socket_client):
    username = input("Enter username:")
    password = input("Enter password:")
    message = f"REGISTER:{username}:{password}"
    socket_client.send(message.encode('utf-8'))
    response = socket_client.recv(8192).decode('utf-8')
    if response == "LOGIN:ACKSTATUS:0":
        print(f"Successfully created user account {username}")
    elif response == "LOGIN:ACKSTATUS:1":
        print(f"Error: User {username} already exists", file=sys.stderr)
    elif response == "LOGIN:ACKSTATUS:2":
        pass


def deal_mode(socket_client):
    mode = input("Do you want to have a room list as player or viewer? (Player/Viewer)").strip().lower()
    while mode not in ["player", "viewer"]:
        print("Unknown input.")
        mode = input("Do you want to have a room list as player or viewer? (Player/Viewer): ").strip().lower()
    message = "ROOMLIST:" + mode.upper()
    socket_client.send(message.encode('utf-8'))
    response = socket_client.recv(8192).decode('utf-8')

    if response == "ROOMLIST:ACKSTATUS:1":
        print("ClientError: Please input a valid mode.")
    elif response == "BADAUTH":
        print("Error: You must be logged in to perform this action", file=sys.stderr)
    else:
        room_list = response.split(":", 3)[-1]
        print(f"Room available to join as {mode}: " + room_list)


def deal_join(socket_client):
    global now_status
    name = input("Enter room name you want to join: ")
    mode = input("You wish to join the room as: (Player/Viewer)").lower()
    while mode not in ["player", "viewer"]:
        print("Unknown input.")
        mode = input("Do you want to have a room list as player or viewer? (Player/Viewer): ").strip().lower()
    message = "JOIN:" + name + ":" + mode.upper()
    socket_client.send(message.encode('utf-8'))
    response = socket_client.recv(8096).decode('utf-8')
    if response == "JOIN:ACKSTATUS:0":
        print(f"Successfully joined room {name} as a {mode}")
        if mode == "viewer":
            now_status = "IN_GAME_VIEWERS"
        else:
            now_status = "IN_GAME_PLAYERS"
    elif response == "BADAUTH":
        print("Error: You must be logged in to perform this action", file=sys.stderr)
    elif response == "JOIN:ACKSTATUS:1":
        print(f"Error: No room named {name}", file=sys.stderr)
    elif response == "JOIN:ACKSTATUS:2":
        print(f"Error: The room {name} already has 2 players", file=sys.stderr)
    elif response == "JOIN:ACKSTATUS:3":
        pass
    next_response = socket_client.recv(8096).decode('utf-8')
    if next_response.startswith("INPROGRESS:"):
        no_use, current_player, player2 = next_response.split(":")
        print(f"Match between {current_player} and {player2} is currently in progress, it is {current_player}’s turn")


def create_room(socket_client):
    global now_status
    name = input("Enter room name you want to create:")
    message = "CREATE:" + name
    socket_client.send(message.encode('utf-8'))
    while True:
        response = socket_client.recv(8096).decode('utf-8')
        if response == "BEGIN":
            break
        if response == "CREATE:ACKSTATUS:0":
            print(f"Successfully created room {name}")
            print("Waiting for other player...")
            now_status = "IN_GAME_PLAYERS"
        elif response == "CREATE:ACKSTATUS:1":
            print(f"Error: Room {name} is invalid", file=sys.stderr)
        elif response == "CREATE:ACKSTATUS:2":
            print(f"Error: Room {name} already exists", file=sys.stderr)
        elif response == "CREATE:ACKSTATUS:3":
            print(f"Error: Server already contains a maximum of 256 rooms", file=sys.stderr)
        elif response == "BADAUTH":
            print("Error: You must be logged in to perform this action", file=sys.stderr)
        elif response == "CREATE:ACKSTATUS:4":
            pass


def game_view(response, socket_client):
    no_use, player1, player2 = response.split(":")
    current_player = player1
    print(f"Match between {player1} and {player2} is currently in progress, it is {current_player}’s turn")
    while True:
        answer = socket_client.recv(8096).decode('utf-8')
        if answer.startswith("BOARDSTATUS:"):
            no_use, code = answer.split(":")
            game.print_code_board(code)
            if current_player == player1:
                current_player = player2
            else:
                current_player = player1
            print(f"# it is the next player {current_player}’s turn")
        elif answer.startswith("GAMEEND:"):
            line_size = answer.split(":")
            if line_size == 4:
                no_use, code, number, winner = answer.split(":")
                if number == "0":
                    print(f"{winner} has won this game")
                elif number == "2":
                    print(f"{winner} won due to the opposing player forfeiting")
            else:
                no_use, code, number = answer.split(":")
                if number == "1":
                    print("Game ended in a draw")
            break


def game_start(response, socket_client):
    global player_name
    no_use, player1, player2 = response.split(":")
    print(f"match between {player1} and {player2} will commence, it is currently {player1}’s turn.")
    current_player = player1
    row = 0
    # if player1 == socket_client:
    #     print("please send the coordinate")
    # coordinate = input("PLACE:<x>:<y>:")
    # socket_client.send(coordinate.encode('utf-8'))
    while True:
        if current_player == player_name:
            while True:
                try:
                    column = int(input("Enter column (0-2): ").strip())
                    if column < 0 or column > 2:
                        print("Column values must be an integer between 0 and 2.")
                        continue
                    row = int(input("Enter row (0-2): ").strip())
                    if row < 0 or row > 2:
                        print("Row values must be an integer between 0 and 2.")
                        continue
                    break
                except ValueError:
                    print("Column/Row values must be an integer between 0 and 2.")
                 # 检查坐标是否已被占用（这里假设客户端可以有一个棋盘状态）
            coordinate = f"PLACE:{column}:{row}"
            socket_client.send(coordinate.encode('utf-8'))
        answer = socket_client.recv(8096).decode('utf-8')
        if answer.startswith("BOARDSTATUS:"):
            no_use, code = answer.split(":")
            game.print_code_board(code)
            if current_player == player1:
                current_player = player2
            else:
                current_player = player1
            if player_name == current_player:
                print("It is the current player’s turn")
            else:
                print("It is the opposing player’s turn")
        elif answer.startswith("GAMEEND:"):
            line_size = answer.split(":")
            if line_size == 4:
                no_use, code, number, winner = answer.split(":")
                if number == "0":
                    if winner == player_name:
                        print("Congratulations, you won!")
                    else:
                        print("Sorry you lost. Good luck next time.")
                elif number == "2":
                    print(f"{winner} won due to the opposing player forfeiting")
            else:
                no_use, code, number = answer.split(":")
                if number == "1":
                    print("Game ended in a draw")
            break







def main(args: list[str]) -> None:
    global now_status
    # 连接到服务器
    # socket_client = client_start()
    # # 处理登录逻辑
    # if login(socket_client):
    #     # 登录成功后处理消息发送
    #     send_receiver(socket_client)
    if len(args) != 2:
        print("Error: Expecting 2 arguments: <server address> <port>")
        sys.exit(1)
    server_address = args[0]
    port = int(args[1])
    socket_client = client_start(server_address, port)
    user_input = ''
    try:
        while True:
            if now_status == "NOT_IN_ROOM":
                user_input = input("Enter one of command (LOGIN, REGISTER, ROOMLIST, CREATE, JOIN, QUIT)").strip().upper()
                if user_input == "QUIT":
                    print("Exiting client.")
                    break
                elif user_input == "LOGIN":
                    login(socket_client)
                elif user_input == "REGISTER":
                    register(socket_client)
                elif user_input == "ROOMLIST":
                    deal_mode(socket_client)
                elif user_input == "CREATE":
                    create_room(socket_client)
                elif user_input == "JOIN":
                    deal_join(socket_client)
                else:
                    print("Unknown command: <unknown command name>")
                    continue
                # response = socket_client.recv(8096).decode('utf-8')
                # if response == "BADAUTH":
                #     print("Error: You must be logged in to perform this action", file=sys.stderr)
                #     print(f"there is response: {response}")
                #     continue


            elif now_status == "IN_GAME_PLAYERS":
                user_input = input("Enter one of command(PLACE, FOREFIT, QUIT)").strip().upper()
                if user_input == "QUIT":
                    print("Exiting client.")
                    break
                # elif user_input == "PLACE":
                #     game_start(socket_client)
                elif user_input == "FORFEIT":
                    socket_client.send("FOREIT".encode('utf-8'))
                else:
                    print("Unknown command: <unknown command name>")
                    continue

                response = socket_client.recv(8096).decode('utf-8')
                if response.startswith("BEGIN:"):
                    game_start(response, socket_client)
                elif response.startswith("INPROGRESS:"):
                    game_view(response, socket_client)
                elif response == "BADAUTH":
                    print("Error: You must be logged in to perform this action", file=sys.stderr)
                    print(f"there is response: {response}")
                    continue
                
            elif now_status == "IN_GAME_VIEWERS":
                user_input = input("Enter one of command(QUIT)").strip().upper()
                if user_input == "QUIT":
                    print("Exiting client.")
                    break
                else:
                    print("Unknown command: <unknown command name>")
                    continue






    except KeyboardInterrupt:
        print("\nClient closed by user.")
    finally:
        socket_client.close()


    # register(socket_client)


if __name__ == "__main__":
    main(sys.argv[1:])
