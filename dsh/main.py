# 让窗口用 utf-8 显示中文，不然打印中文会变成乱码
import sys
sys.stdout.reconfigure(encoding="utf-8")

# ============================================
# 第一部分：用【列表】统计每个词出现的次数
# ============================================

# 用 with open 打开当前文件夹里的 test1.1.txt，编码用 utf-8
# with 的意思是"临时借用一下"，这个代码块一结束，文件会自动关掉
# 所以不需要再手动写 file.close() 了
with open("test1.1.txt", "r", encoding="utf-8") as file:
    # 一次把文件里所有内容读成一整段字符串
    # 注意这一行要缩进，因为它属于 with 管的那块代码
    text = file.read()

# 缩进退回来了，说明 with 那块已经结束，文件已经被自动关闭

# 把整段文字按空格/换行切成一个个单词，得到单词列表
# 顺便用 lower() 把所有单词都变成小写，这样 The 和 the 会算成同一个词
words = text.lower().split()

# 准备两个空列表：
# words_list 用来放已经见过的单词（每个只放一次）
# counts_list 用来放它们各自出现的次数，位置和 words_list 一一对应
words_list = []
counts_list = []

# 挨个看每个单词
for word in words:
    # 假设这个词是新的（还没在 words_list 里出现过）
    found = False  # found 的意思是"找到了"，先假设没找到

    # 从 0 到 len(words_list)-1 挨个看下标
    for i in range(len(words_list)):
        # 如果第 i 个位置放的就是当前这个词
        if words_list[i] == word:
            # 说明以前见过它：次数加 1
            counts_list[i] = counts_list[i] + 1
            # 记下"找到了"
            found = True
            # 已经找到就没必要再往后找了，跳出里面这层 for
            break

    # 如果整个列表都翻完了还没找到，说明是个新词
    if found == False:
        # 把它加到单词列表最后面
        words_list.append(word)
        # 在次数列表的同一个位置也加一个 1
        counts_list.append(1)

# 打印一下列表版的结果，看看效果
print("===== 方案一：用列表统计 =====")
# 用下标挨个把单词和次数一起打印出来
for i in range(len(words_list)):
    print(words_list[i], ":", counts_list[i])


# ============================================
# 第二部分：用【字典】统计每个词出现的次数（封装成函数）
# ============================================

# def 就是"定义"一个函数：给它取名叫 count_words
# 括号里的 text 是"参数"，意思是"外面谁调用我，就把一段文字递进来放这儿"
def count_words(text):
    # 先把这段文字切成小写的单词列表
    # 注意：切分用的还是传进来的 text，不是从文件读的
    words = text.lower().split()

    # 准备一个空字典：键是"单词"，值是"出现次数"
    # 这个字典在函数里面出生，函数一结束就"消失"——除非用 return 把它送出去
    count_dict = {}

    # 挨个看每个单词
    for word in words:
        # 用 if 判断：这个单词在不在字典的键里面
        if word in count_dict:
            # 在的话，说明以前出现过，把它的次数加 1
            count_dict[word] = count_dict[word] + 1
        else:
            # 不在的话，说明是第一次见，记成 1
            count_dict[word] = 1

    # return 把 count_dict 这个字典"交出去"，交给调用这个函数的地方
    # 函数执行到 return 就立刻结束，后面的代码不再执行
    return count_dict


# ============================================
# 下面开始"用"这个函数
# ============================================

# 先读文件，把整篇文章读成一整段文字（同样用 with open，省掉手动 close）
with open("test1.1.txt", "r", encoding="utf-8") as file:
    text = file.read()

# 把读到的文字交给 count_words，它会返回一个统计好的字典，存到 result 里
result = count_words(text)

# 打印字典版的结果
print()
print("===== 方案二：用字典统计 =====")
# 挨个拿出字典里的每一对：键和值
for word, count in result.items():
    print(word, ":", count)

# 打印一共出现了多少种不同的单词
print()
print("不同的单词一共有", len(result), "种")

# 再拿一段随手写的文字调用同一个函数，看看它是不是真的"通用"
print()
print("===== 用函数统计一句新的话 =====")
print(count_words("苹果 香蕉 苹果 橘子"))