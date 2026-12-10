import json
from cryptography.fernet import Fernet

# 生成密钥并保存到文件
key = "AC01KyhyHqBxmpmOOJZwvX3mTWSzhNbBqjab3L58pqg="
# 初始化加密器
cipher = Fernet(key)


def enCode(file, data):
    json_data = json.dumps(data).encode()
    encrypted_data = cipher.encrypt(json_data)
    # 保存加密数据到文件
    with open(file, "wb") as encrypted_file:
        encrypted_file.write(encrypted_data)
    return True


def unCode(file):
    # 读取并解密数据
    with open(file, "rb") as encrypted_file:
        encrypted_data = encrypted_file.read()
    decrypted_data = cipher.decrypt(encrypted_data)

    # 将解密的数据转换回 JSON 格式
    data = json.loads(decrypted_data.decode())
    return data
