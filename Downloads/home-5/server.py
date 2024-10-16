import os.path
import sys
import socket
import select
import bcrypt
import json
import game

have_login = []
player_room = {}
viewer_room = {}
socket_to_username = {}
user_data_path = None
user_data = None


# def load_file():
#     try:
#         with open(user_file, 'r') as f:
#             return json.load(f)
#     except FileNotFoundError:
#         return {}


def save_data(user_data, user_data_path):
    try:
        with open(user_data_path, 'w') as f:
            json.dump(user_data, f, indent=4)
        print("User data saved successfully.")
    except Exception as e:
        print(f"Fail to save user data: {e}")

# def handle_iflogin(socket_client):
#     if socket_client not in have_login:
#         socket_client.send("BADAUTH".encode('utf-8'))


def server(port, host=""):
    socketserver = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    socketserver.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
    socketserver.bind((host, port))
    socketserver.listen(200)
    print(f"localhost: {host}, port: {port}")
    return socketserver


def deal_room_list(message, the_socket):
    if not check_login(the_socket):
        return
    try:
        no_use, mode = message.split(":")
        mode = mode.strip().upper()  # 统一将模式转为大写字母进行比较
        if mode == "PLAYER":
            line = ''
            i = 0
            keys = list(player_room.keys())
            while i < len(keys):
                if i != len(keys) - 1:
                    line = line + keys[i] + ","
                else:
                    line += keys[i]
                i += 1
            the_socket.send(("ROOMLIST:ACKSTATUS:0:" + line).encode('utf-8'))
        elif mode == "VIEWER":
            line = ''
            i = 0
            keys = list(viewer_room.keys())
            while i < len(keys):
                if i != len(keys) - 1:
                    line = line + keys[i] + ","
                else:
                    line += keys[i]
                i += 1
            the_socket.send(("ROOMLIST:ACKSTATUS:0:" + line).encode('utf-8'))
        else:
            # 进入到这里了竟然
            the_socket.send("ROOMLIST:ACKSTATUS:1".encode('utf-8'))
    except ValueError:
        the_socket.send("ROOMLIST:ACKSTATUS:1".encode('utf-8'))


def begin_the_game(name):
    player1 = player_room[name]["player"][0]
    player2 = player_room[name]["player"][1]
    player1_name = socket_to_username.get(player1, "Unknown")
    player2_name = socket_to_username.get(player2, "Unknown")
    player1.send(f"BEGIN:{player1_name}:{player2_name}".encode('utf-8'))
    player2.send(f"BEGIN:{player1_name}:{player2_name}".encode('utf-8'))
    for the_socket in viewer_room[name]:
        the_socket.send(f"BEGIN:{player1_name}:{player2_name}".encode('utf-8'))
    # board = game.create_board()
    # player_room[name]["board"] = board


def deal_create_room(message, the_socket):
    if not check_login(the_socket):
        return
    try:
        no_use, name = message.split(":")
        if len(name) > 20:
            the_socket.send(("CREATE:ACKSTATUS:1").encode('utf-8'))
            return
        for value in name:
            if not (value.isalpha() or value.isdigit() or value in ['-', '_', ' ']):
                the_socket.send(("CREATE:ACKSTATUS:1").encode('utf-8'))
                return
        if name in player_room:
            the_socket.send(("CREATE:ACKSTATUS:2").encode('utf-8'))
            return
        if len(player_room) >= 256:
            the_socket.send(("CREATE:ACKSTATUS:3").encode('utf-8'))
            return
        # player_room[name] = [the_socket]
        board = game.create_board()
        player_room[name] = {"player": [the_socket], "current_player": the_socket, "board": board}
        viewer_room[name] = []
        the_socket.send(("CREATE:ACKSTATUS:0").encode('utf-8'))
        while len(player_room[name]) < 2:
            continue
        for socket_name in player_room[name]:
            socket_name.send("BEGIN".encode('utf-8'))

    except ValueError:
        the_socket.send("ROOMLIST:ACKSTATUS:4".encode('utf-8'))


def deal_join_room(message, the_socket):
    if not check_login(the_socket):
        return
    try:
        no_use, name, mode = message.split(":")

        if name not in player_room.keys():
            the_socket.send("JOIN:ACKSTATUS:1".encode('utf-8'))
        elif mode == "PLAYER" and len(player_room[name]) == 2:
            the_socket.send("JOIN:ACKSTATUS:2".encode('utf-8'))
        elif mode == "VIEWER":
            the_socket.send("JOIN:ACKSTATUS:0".encode('utf-8'))
            viewer_room[name].append(the_socket)
            current_play = player_room[name]["current_player"]
            if player_room[name]["player"][0] == current_play:
                oppose_player = player_room[name]["player"][1]
            else:
                oppose_player = player_room[name]["player"][0]
            current_player_name = socket_to_username.get(current_play, "Unknown")
            opposing_player_name = socket_to_username.get(oppose_player, "Unknown")
            the_socket.send(f"INPROGRESS:{current_player_name}:{opposing_player_name}".encode('utf-8'))
        elif mode == "PLAYER":
            # player_room[name].append(the_socket)
            the_socket.send("JOIN:ACKSTATUS:0".encode('utf-8'))
            if len(player_room[name]["player"]) == 1:
                begin_the_game(name)
            player_room[name]["player"].append(the_socket)
    except ValueError:
        the_socket.send("ROOMLIST:ACKSTATUS:3".encode('utf-8'))


def deal_exit(message, the_socket):
    if not check_login(the_socket):
        return
    # if_false_exit = False
    # if not message:
    #     if_false_exit = True
    board = game.create_board()
    opposing_player = ''
    room_name = ''
    for name_room in player_room:
        if the_socket == player_room[name_room]["player"][0]:
            opposing_player = player_room[name_room]["player"][1]
            board = player_room[name_room]["board"]
            room_name = name_room
            break
        elif the_socket == player_room[name_room]["player"][1]:
            opposing_player = player_room[name_room]["player"][0]
            board = player_room[name_room]["board"]
            room_name = name_room
            break
    code = game.show_code(board)
    opposing_player_name = socket_to_username.get(opposing_player, "Unknown")
    for socket_client in viewer_room[room_name]:
        socket_client.send(f"GAMEEND:{code}:2:{opposing_player_name}".encode('utf-8'))
    for socket_client in player_room[room_name]["player"]:
        socket_client.send(f"GAMEEND:{code}:2:{opposing_player_name}".encode('utf-8'))
    del player_room[room_name]
    del viewer_room[room_name]


def deal_move(message, the_socket):
    if not check_login(the_socket):
        return
    game_won = game_drawn = False
    player = ' '
    board = game.create_board()
    next_player = ''
    room_name = ''
    for name_room in player_room:
        if the_socket == player_room[name_room]["player"][0]:
            player = 'X'
            next_player = player_room[name_room]["player"][1]
            board = player_room[name_room]["board"]
            room_name = name_room
            break
        elif the_socket == player_room[name_room]["player"][1]:
            player = 'O'
            next_player = player_room[name_room]["player"][0]
            board = player_room[name_room]["board"]
            room_name = name_room
            break
    no_use, x, y = message.split(":")
    x = int(x.strip())
    y = int(y.strip())
    board[y][x] = player
    player_room[room_name]["current_player"] = next_player
    code = game.show_code(board)
    line = "BOARDSTATUS:" + code
    the_socket.send(line.encode('utf-8'))
    next_player.send(line.encode('utf-8'))
    player_name = socket_to_username.get(the_socket, "Unknown")
    next_player_name = socket_to_username.get(next_player, "Unknown")
    game_won = game.player_wins(player, board)
    game_drawn = game.players_draw(board)
    if game_won:
        line = "GAMEEND:" + code + ":0:" + player_name
        for socket_client in viewer_room[room_name]:
            socket_client.send(line.encode('utf-8'))
        for socket_client in player_room[room_name]["player"]:
            socket_client.send(line.encode('utf-8'))
    elif game_drawn:
        line = "GAMEEND:" + code + ":1"
        for socket_client in viewer_room[room_name]:
            socket_client.send(line.encode('utf-8'))
        for socket_client in player_room[room_name]["player"]:
            socket_client.send(line.encode('utf-8'))
    if not message:
        return
    del player_room[room_name]
    del viewer_room[room_name]


def check_login(the_socket):
    if the_socket not in have_login:
        the_socket.send("BADAUTH".encode('utf-8'))
        return False
    return True


def deal_connection(socketserver, user_data, user_data_path):
    list_socket = [socketserver]
    client = {}
    while True:
        socket_read, _, socket_exception = select.select(list_socket, [], list_socket)
        for the_socket in socket_read:
            if the_socket == socketserver:
                socket_client, client_address = socketserver.accept()
                list_socket.append(socket_client)
                client[socket_client] = client_address
                print(f"there is a new client {client_address}")
            else:
                try:
                    message = the_socket.recv(8192).decode('utf-8')
                    if not message:
                        if_in = False
                        for name_room in player_room:
                            if the_socket in name_room["player"]:
                                if_in = True
                        if not if_in:
                            client.pop(the_socket, None)
                            list_socket.remove(the_socket)
                            continue
                        deal_exit(message, the_socket)
                    elif message.startswith("LOGIN:"):
                        print(f"Received message from {client[the_socket]}: {message}")
                        deal_login(message, the_socket, user_data, user_data_path)
                    elif message.startswith("REGISTER:"):
                        print(f"Received message from {client[the_socket]}: {message}")
                        deal_register(message, the_socket, user_data, user_data_path)
                    elif message.startswith("ROOMLIST:"):
                        deal_room_list(message, the_socket)
                    elif message.startswith("CFREATE:"):
                        deal_create_room(message, the_socket)
                    elif message.startswith("JOIN:"):
                        deal_join_room(message, the_socket)
                    elif message.startswith("PLACE:"):
                        deal_move(message, the_socket)
                    elif message == "FORFEIT":
                        deal_exit(message, the_socket)
                    else:
                        if the_socket not in have_login:
                            the_socket.send("BADAUTH".encode('utf-8'))

                except Exception as e:
                    print(f"Error message: {e}")
                    list_socket.remove(the_socket)
                    client.pop(the_socket, None)


def deal_register(message, socket_client, user_data, user_data_path):
    try:
        no_use, username, password = message.split(":")
        for user in user_data:
            if username == user["username"]:
                socket_client.send("REGISTER:ACKSTATUS:1".encode('utf-8'))
                print(f"{username} has in datafile")
                return
        hash_pass = bcrypt.hashpw(password.encode('utf-8'), bcrypt.gensalt()).decode('utf-8')
        new_user = {
            "username": username,
            "password": hash_pass
        }
        user_data.append(new_user)
        save_data(user_data, user_data_path)
        socket_client.send("REGISTER:ACKSTATUS:0".encode('utf-8'))
        print(f"{username} build")
    except ValueError:
        socket_client.send("REGISTER:ACKSTATUS:2".encode('utf-8'))
        print("Invalid login message format")


def deal_login(message, socket_client, user_data, user_data_path):
    try:
        no_use, username, password = message.split(":")
        password = password.strip()
        for user in user_data:
            if username == user["username"]:
                stored_password = user["password"]
                if bcrypt.checkpw(password.encode('utf-8'), stored_password.encode('utf-8')):
                    socket_client.send("LOGIN:ACKSTATUS:0".encode('utf-8'))
                    print(f"{username} authenticated successfully")
                    have_login.append(socket_client)
                    socket_to_username[socket_client] = username
                else:
                    socket_client.send("LOGIN:ACKSTATUS:2".encode('utf-8'))
                    print(f"{username} , wrong password")
                return
        socket_client.send("LOGIN:ACKSTATUS:1".encode('utf-8'))
        print(f"not found {username}")
    except ValueError:
        socket_client.send("LOGIN:ACKSTATUS:3".encode('utf-8'))
        print("Invalid login message format")




def load_user_data(user_data_base):
    if not os.path.exists(user_data_base):
        print(f"Error: {user_data_base} doesn't exist.")
        sys.exit(1)
    try:
        with open(user_data_base, 'r') as db_file:
            user_data = json.load(db_file)
    except json.JSONDecodeError:
        print(f"Error: {user_data_base} is not in a valid JSON format.")
        sys.exit(1)
    if not isinstance(user_data, list):
        print(f"Error: {user_data_base} is not a JSON array.")
        sys.exit(1)
    for user in user_data:
        if "username" not in user or "password" not in user:
            print(f"Error: {user_data_base} contains invalid user record formats.")
            sys.exit(1)
    return user_data


def main(args: list[str]) -> None:
    if len(args) != 1:
        print("Error: Expecting 1 argument: < server config path >.")
        sys.exit(1)

    config_path = args[0]
    if not os.path.exists(config_path):
        print(f"Error: {config_path} doesn't exist.")
        sys.exit(1)
    try:
        with open(config_path, 'r') as config_file:
            config = json.load(config_file)
    except json.JSONDecodeError:
        print(f"Error: {config_path} is not in a valid JSON format.")
        sys.exit(1)
    except Exception as e:
        print(f"Error: Failed to read config file: {e}")
        sys.exit(1)
    missing_keys = []
    if "port" not in config:
        missing_keys.append("port")
    if "userDatabase" not in config:
        missing_keys.append("userDatabase")
    if len(missing_keys) != 0:
        print(f"Error: {config_path} missing key(s): {', '.join(missing_keys)}")
    # 从配置文件中获取服务器配置信息，例如主机和端口
    user_data_path = config["userDatabase"]
    port = config["port"]
    user_data_path = os.path.expanduser(user_data_path)
    user_data = load_user_data(user_data_path)
    socketserver = server(port)
    deal_connection(socketserver, user_data, user_data_path)


if __name__ == "__main__":
    main(sys.argv[1:])





































