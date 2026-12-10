// 综合防护方案
(function secureConsole() {
    // 定义空函数
    const noop = function() {};
    
    // 获取全局对象
    let global;
    try {
        global = Function('return this')();
    } catch (e) {
        global = window;
    }

    // 反调试检测
    try {
        const debugDetection = function() {}.constructor('debugger')('counter');
    } catch (e) {
        // 忽略错误
    }

    // 锁定console属性
    const originalConsole = Object.assign({}, console);
    Object.keys(originalConsole).forEach(method => {
        Object.defineProperty(console, method, {
            configurable: false,
            writable: false,
            value: originalConsole[method].bind(console)
        });
    });

    // 防止window.console被整体替换
    Object.defineProperty(window, 'console', {
        configurable: false,
        writable: false,
        value: console
    });

    // 监控Function构造函数
    const originalFunction = Function.prototype.constructor;
    Function.prototype.constructor = function() {
        const args = Array.from(arguments);
        const lastArg = args[args.length - 1];
        
        if (typeof lastArg === 'string' && 
           (lastArg.includes('console') || lastArg.includes('debugger'))) {
            return function() {};
        }
        return originalFunction.apply(this, args);
    };
})();